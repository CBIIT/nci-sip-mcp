"""Package-owned ingestion and source identity, without MCP fixtures or policy."""

import json
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ncit_index.embeddings import HashingEmbeddingProvider
from ncit_index.errors import IndexBuildError, IndexStateError
from ncit_index.index import LocalIndex
from ncit_index.ingest import IngestError, SourcePage, SourceRecord, SourceRelease, reconcile_pages
from ncit_index.records import Concept
from ncit_index.storage import build_lease


class SourcePagesTest(unittest.TestCase):
    release = SourceRelease("another-vocabulary", "bundle/26+rev:1")
    first = SourceRecord("item/a.1", (("alias", "First"), ("annotation", "Details")))
    second = SourceRecord("b:opaque", (("translation", "Second"),))

    def pages(self):
        return {
            None: SourcePage(self.release, (self.first,), 2, "opaque/next+1"),
            "opaque/next+1": SourcePage(self.release, (self.second,), 2),
        }

    def test_consumes_two_verified_opaque_pages_without_ncit_fields(self):
        pages = self.pages()
        requested = []

        def read(cursor):
            requested.append(cursor)
            return pages[cursor]

        with reconcile_pages(self.release, read) as records:
            self.assertEqual(requested, [None, "opaque/next+1"])
            self.assertEqual(list(records), [self.first, self.second])

    def test_refuses_a_mixed_source_or_version_before_exposing_any_records(self):
        for release in (
            replace(self.release, source="other"),
            replace(self.release, version="bundle/26+rev:2"),
        ):
            pages = self.pages()
            pages["opaque/next+1"] = replace(pages["opaque/next+1"], release=release)
            with (
                self.subTest(release=release),
                self.assertRaisesRegex(IngestError, "source or version"),
                reconcile_pages(self.release, pages.__getitem__),
            ):
                self.fail("No record should be passed to a writer")

    def test_refuses_unpinned_identity_before_requesting_a_page(self):
        def unexpected_page(_cursor):
            self.fail("An unpinned request must not read any pages")

        for release in (replace(self.release, source=" \t"), replace(self.release, version="")):
            with (
                self.subTest(release=release),
                self.assertRaisesRegex(IngestError, "source and release version must be pinned"),
                reconcile_pages(release, unexpected_page),
            ):
                self.fail("No record should be passed to a writer")

    def test_refuses_empty_keys_and_invalid_totals_before_exposing_any_records(self):
        cases = [({"records": (replace(self.second, key=""),)}, "missing record key")]
        cases.extend(
            ({"total": total}, "no positive integer total") for total in (0, -1, True, 2.0, "2")
        )
        for change, reason in cases:
            pages = self.pages()
            pages["opaque/next+1"] = replace(pages["opaque/next+1"], **change)
            with self.subTest(change=change):
                with (
                    self.assertRaisesRegex(IngestError, reason) as rejected,
                    reconcile_pages(self.release, pages.__getitem__),
                ):
                    self.fail("No record should be passed to a writer")
                self.assertIs(type(rejected.exception), IngestError)

    def test_refuses_duplicate_keys_stalled_continuations_and_unverified_ends(self):
        cases = (
            ({"records": (self.first,)}, "duplicate"),
            ({"continuation": "opaque/next+1"}, "continuation"),
            ({"records": (), "continuation": "different"}, "continuation"),
            ({"total": 3}, "total changed"),
            ({"records": ()}, "incomplete"),
        )
        for change, reason in cases:
            pages = self.pages()
            pages["opaque/next+1"] = replace(pages["opaque/next+1"], **change)
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(IngestError, reason),
                reconcile_pages(self.release, pages.__getitem__),
            ):
                self.fail("No record should be passed to a writer")


class IndexSourceTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.index = LocalIndex(Path(directory))
        self.provider = HashingEmbeddingProvider()
        self.concept = Concept(
            "C1", "One", "NCI Thesaurus", "ncit", "v1", None, "2026-06-29T00:00:00Z", "active_cache"
        )

    def test_other_source_cannot_build_or_merge_into_a_populated_store(self):
        active = self.index.upsert_concepts([self.concept], None, self.provider)
        foreign = replace(self.concept, terminology="other", code="C2")
        for operation in (self.index.build, self.index.upsert_concepts):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(IndexStateError, "source"):
                    operation([foreign], None, self.provider)
                self.assertEqual(self.index.get_active_manifest(), active)
                self.assertEqual(self.index.list_builds(), [active])

    def test_unbound_package_can_rebuild_and_activate_a_non_ncit_source(self):
        candidate = self.index.build(
            [replace(self.concept, terminology="another-source")], None, self.provider
        )
        rebuilt = self.index.rebuild(candidate.build_id, self.provider)
        self.index.activate(rebuilt.build_id)

        hits, total, manifest = self.index.search_page(
            "One", self.provider, mode="bm25", requested_source="another-source"
        )

        self.assertEqual(
            (manifest.build_id, manifest.terminology, total),
            (
                rebuilt.build_id,
                "another-source",
                1,
            ),
        )
        self.assertEqual([hit.concept.code for hit in hits], [self.concept.code])

    def test_mixed_or_blank_input_sources_are_build_errors_on_an_empty_store(self):
        for operation in ("build", "upsert_concepts"):
            for records, error in (
                ([self.concept, replace(self.concept, terminology="other", code="C2")], "source"),
                ([replace(self.concept, terminology="")], "source"),
                ([replace(self.concept, terminology=" \t")], "source"),
                ([replace(self.concept, release_version=" \t")], "release version"),
            ):
                with (
                    self.subTest(operation=operation, records=records),
                    TemporaryDirectory() as path,
                ):
                    index = LocalIndex(Path(path))
                    with self.assertRaisesRegex(IndexBuildError, error) as rejected:
                        getattr(index, operation)(records, None, self.provider)
                    self.assertIs(type(rejected.exception), IndexBuildError)
                    self.assertIsNone(index.get_active_manifest())
                    self.assertEqual(index.list_builds(), [])

    def test_writers_reject_conflicting_raw_identity_without_completing_a_build(self):
        conflicts = (
            ("terminology", "other"),
            ("version", "other"),
            ("terminology", None),
            ("version", None),
        )
        for field, value in conflicts:
            for operation in ("build", "upsert_concepts"):
                with (
                    self.subTest(field=field, value=value, operation=operation),
                    TemporaryDirectory() as path,
                ):
                    index = LocalIndex(Path(path))
                    active = index.upsert_concepts([self.concept], None, self.provider)
                    bad = replace(self.concept, code="C2", raw={field: value})

                    with self.assertRaisesRegex(IndexBuildError, "raw identity") as rejected:
                        getattr(index, operation)([self.concept, bad], None, self.provider)
                    self.assertIs(type(rejected.exception), IndexBuildError)
                    self.assertEqual(index.get_active_manifest(), active)
                    self.assertEqual(index.list_builds(), [active])

    def test_sample_rejects_conflicting_duplicate_inputs_in_both_orders_without_writes(self):
        good = self.concept
        for bad, reason in (
            (replace(good, terminology="other"), "source"),
            (replace(good, release_version="v2"), "release version"),
            (replace(good, raw={"terminology": "other"}), "raw identity"),
            (replace(good, raw={"version": "v2"}), "raw identity"),
            (replace(good, raw={"terminology": None}), "raw identity"),
            (replace(good, raw={"version": None}), "raw identity"),
        ):
            for records in ((bad, good), (good, bad)):
                with self.subTest(records=records), TemporaryDirectory() as path:
                    index = LocalIndex(Path(path))
                    index.upsert_concepts([good], None, self.provider)
                    index.upsert_concepts([good], None, self.provider)
                    index.build([good], None, self.provider)
                    with index._connect() as conn:
                        snapshot = list(conn.iterdump())

                    with self.assertRaisesRegex(IndexBuildError, reason) as rejected:
                        index.upsert_concepts(records, None, self.provider)
                    self.assertIs(type(rejected.exception), IndexBuildError)
                    with index._connect() as conn:
                        self.assertEqual(list(conn.iterdump()), snapshot)

    def test_sample_keeps_last_valid_duplicate_with_omitted_raw_identity(self):
        first = replace(self.concept, raw={"terminology": "ncit", "version": "v1"})
        last = replace(self.concept, preferred_name="Last")

        active = self.index.upsert_concepts([first, last], None, self.provider)

        manifest, result = self.index.get_concept_snapshot(last.code)
        self.assertEqual(manifest, active)
        self.assertEqual(active.concept_count, 1)
        self.assertEqual(result, last)

    def test_a_live_foreign_builder_blocks_writes_but_its_abandoned_build_does_not(self):
        for operation in ("build", "upsert_concepts"):
            with self.subTest(operation=operation), TemporaryDirectory() as path:
                index = LocalIndex(Path(path))
                foreign = replace(self.concept, terminology="other")
                with (
                    patch.object(self.provider, "embed", side_effect=KeyboardInterrupt),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    index.build([foreign], None, self.provider)
                with index._connect() as conn:
                    build = conn.execute("SELECT build_id FROM manifests WHERE state='building'")
                    (abandoned,) = build.fetchone()
                write = getattr(index, operation)
                with (
                    build_lease(index.data_dir, abandoned),
                    self.assertRaisesRegex(IndexStateError, "source"),
                ):
                    write([self.concept], None, self.provider)

                result = write([self.concept], None, self.provider)

                self.assertEqual(result.terminology, "ncit")
                with index._connect() as conn:
                    self.assertEqual(
                        [row[0] for row in conn.execute("SELECT build_id FROM manifests")],
                        [result.build_id],
                    )

    def test_serving_reads_share_each_active_build_check_across_handles(self):
        first = self.index.upsert_concepts([self.concept], None, self.provider)
        next_build = self.index.build([replace(self.concept, code="C2")], None, self.provider)
        reader = LocalIndex(self.index.data_dir)
        connect = LocalIndex._connect
        statements = []

        @contextmanager
        def traced(index):
            with connect(index) as conn:
                conn.set_trace_callback(statements.append)
                yield conn

        def check_count():
            return sum("MAX(" in sql and "$.terminology" in sql for sql in statements)

        with patch.object(LocalIndex, "_connect", traced):
            self.assertEqual(reader.verify_active(self.provider).build_id, first.build_id)
            self.assertEqual(check_count(), 1)

        for target, code, cold in ((first, "C1", 0), (next_build, "C2", 1), (first, "C1", 0)):
            self.index.activate(target.build_id)
            statements.clear()
            with self.subTest(build=target.build_id), patch.object(LocalIndex, "_connect", traced):
                for handle in (reader, self.index, reader):
                    hits, total, manifest = handle.search_page("One", self.provider, mode="bm25")
                    self.assertEqual(([hit.concept.code for hit in hits], total), ([code], 1))
                    self.assertEqual(manifest.build_id, target.build_id)
                self.assertEqual(reader.get_active_manifest().build_id, target.build_id)
                self.assertEqual(check_count(), cold)

    def assert_foreign_target_refused(self, target, active):
        self.index.build([self.concept], None, self.provider)
        # Keep the target internally consistent so only the whole-store rule can reject it.
        with self.index._connect() as conn:
            conn.execute(
                "UPDATE manifests SET payload=? WHERE build_id=?",
                (json.dumps(replace(target, terminology="other").to_dict()), target.build_id),
            )
            conn.execute(
                "UPDATE concepts SET payload=json_set(payload, '$.terminology', 'other') "
                "WHERE build_id=?",
                (target.build_id,),
            )
        before = self.index.list_builds()
        with self.assertRaisesRegex(IndexStateError, "different source"):
            self.index.activate(target.build_id)
        self.assertEqual(self.index.get_active_manifest(), active)
        self.assertCountEqual(self.index.list_builds(), before)

    def test_activation_refuses_a_candidate_from_another_source(self):
        active = self.index.upsert_concepts([self.concept], None, self.provider)
        candidate = self.index.build([replace(self.concept, code="C2")], None, self.provider)
        self.assert_foreign_target_refused(candidate, active)

    def test_rollback_refuses_a_predecessor_from_another_source(self):
        previous = self.index.upsert_concepts([self.concept], None, self.provider)
        active = self.index.upsert_concepts([replace(self.concept, code="C2")], None, self.provider)
        self.assert_foreign_target_refused(previous, active)

    def test_rollback_refuses_legacy_mixed_records_under_one_source_manifest(self):
        previous = self.index.upsert_concepts(
            [self.concept, replace(self.concept, code="C2")], None, self.provider
        )
        active = self.index.upsert_concepts([replace(self.concept, code="C3")], None, self.provider)
        # Older schema-6 writers could label a mixed build with the first source.
        with self.index._connect() as conn:
            conn.execute(
                "UPDATE concepts SET payload=json_set(payload, '$.terminology', ?) "
                "WHERE build_id=? AND code=?",
                ("other", previous.build_id, "C2"),
            )

        with self.assertRaisesRegex(IndexStateError, "source"):
            self.index.activate(previous.build_id)

        self.assertEqual(self.index.get_active_manifest(), active)
        self.assertCountEqual(
            [row.build_id for row in self.index.list_builds()], [active.build_id, previous.build_id]
        )

    def test_raw_identity_conflicts_refuse_rollback_without_pruning_the_standby(self):
        conflicts = (
            ("terminology", "other"),
            ("version", "other"),
            ("terminology", None),
            ("version", None),
        )
        for field, value in conflicts:
            with self.subTest(field=field, value=value), TemporaryDirectory() as path:
                index = LocalIndex(Path(path))
                previous = index.upsert_concepts([self.concept], None, self.provider)
                active = index.upsert_concepts([self.concept], None, self.provider)
                standby = index.build([self.concept], None, self.provider)
                self.corrupt_raw_identity(index, previous, field, value)

                with self.assertRaisesRegex(IndexStateError, "source and release"):
                    index.activate(previous.build_id)

                self.assertEqual(index.get_active_manifest(), active)
                self.assertCountEqual(
                    [build.build_id for build in index.list_builds()],
                    [previous.build_id, active.build_id, standby.build_id],
                )

    def test_raw_identity_conflicts_refuse_rebuild_and_sample_merge_before_writing(self):
        previous = self.index.upsert_concepts([self.concept], None, self.provider)
        active = self.index.upsert_concepts([self.concept], None, self.provider)
        self.corrupt_raw_identity(self.index, active, "version", None)
        for operation, arguments in (
            (self.index.rebuild, (active.build_id, self.provider)),
            (self.index.upsert_concepts, ([replace(self.concept, code="C2")], None, self.provider)),
        ):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(IndexStateError, "source and release"):
                    operation(*arguments)
                self.assertCountEqual(
                    self.index.list_builds(), [replace(previous, active=False), active]
                )
                with self.index._connect() as conn:
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM manifests").fetchone()[0], 2
                    )
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0], 2)

    @staticmethod
    def corrupt_raw_identity(index, manifest, field, value):
        # Simulate payloads persisted by a writer that did not check raw identity.
        with index._connect() as conn:
            conn.execute(
                "UPDATE concepts SET payload=json_set(payload, ?, ?) WHERE build_id=?",
                (f"$.raw.{field}", value, manifest.build_id),
            )
