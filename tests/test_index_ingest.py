"""Package-owned ingestion and source identity, without MCP fixtures or policy."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from ncit_index.embeddings import HashingEmbeddingProvider
from ncit_index.errors import IndexStateError
from ncit_index.index import LocalIndex
from ncit_index.ingest import IngestError, SourcePage, SourceRecord, SourceRelease, reconcile_pages
from ncit_index.records import Concept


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

    def assert_foreign_target_refused(self, target, active):
        # A legacy manifest can be present without having passed the current source guard.
        with self.index._connect() as conn:
            conn.execute(
                "UPDATE manifests SET payload=? WHERE build_id=?",
                (json.dumps(replace(target, terminology="other").to_dict()), target.build_id),
            )
        with self.assertRaisesRegex(IndexStateError, "source"):
            self.index.activate(target.build_id)
        self.assertEqual(self.index.get_active_manifest(), active)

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
