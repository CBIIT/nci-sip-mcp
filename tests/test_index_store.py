"""What this server promises callers over the package's store: texts, scores, filters, events."""

import json
import logging
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from index_cases import (
    activate_sample,
    inactive_build,
    judged,
    open_test_index,
    rewrite_catalog,
    rewrite_payload,
)

from fakes import captured, concept, records
from nci_sip_mcp.context import Context, EmbeddingProvider, HashingEmbeddingProvider
from nci_sip_mcp.errors import PlatformError, correlated
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.index_adapter import STORE_NAME, LocalIndexAdapter, index_event
from nci_sip_mcp.indexing import SemanticIndex
from nci_sip_mcp.invocation import IndexStorageError
from nci_sip_mcp.registry import invoke
from test_server import ServerFixture


class PlaneProvider(EmbeddingProvider):
    """Vectors chosen by the test, as float32 rows like those of the real model."""

    name = "test-only"
    model = "plane"
    revision = "r1"

    def __init__(self, vectors):
        self.vectors = vectors

    def embed(self, texts):
        return list(np.asarray([self.vectors[text] for text in texts], dtype="<f4"))


class IndexedTextTest(ServerFixture):
    def matches(self, query):
        hits, _, _ = self.context.index.search_page(
            query, self.context.embedding_provider, mode="bm25"
        )
        return [(hit.concept.code, hit.matched_on, hit.score) for hit in hits]

    def test_a_concept_is_found_by_name_synonym_and_definition_and_says_which(self):
        activate_sample(
            self.local_index,
            [
                concept(
                    "C1",
                    "Preferred",
                    synonyms=[{"name": "Alias"}, {"name": "Preferred"}, {"name": None}],
                    definitions=[{"definition": "Body"}, {"definition": ""}],
                )
            ],
        )
        for query, kind in (("preferred", "name"), ("alias", "synonym"), ("body", "definition")):
            with self.subTest(query=query):
                self.assertEqual(self.matches(query), [("C1", kind, 1.0)])

    def test_an_exact_preferred_name_wins_in_any_case_form_and_spacing(self):
        activate_sample(
            self.local_index,
            [
                concept("C1", "Merkel", synonyms=[{"name": "Cafe\u0301 au lait"}]),
                concept("C2", "Caf\u00e9  au Lait"),
            ],
        )
        self.assertEqual(self.matches("CAF\u00c9 AU LAIT")[0], ("C2", "name", 1.0))


class HybridScoreTest(ServerFixture):
    def test_hybrid_weighs_bm25_055_and_vector_045(self):
        provider = PlaneProvider({"alpha beta": [1, 0], "alpha": [1, 0], "gamma": [0, 1]})
        path = self.settings.data_dir
        rows = [concept("C1", "alpha"), concept("C2", "gamma")]
        activate_sample(open_test_index(path, provider), rows)
        reader = LocalIndexAdapter(path)
        for vector, expected in (
            ([1, 0], {"C1": 1.0, "C2": 0.0}),
            ([0, 1], {"C1": 0.55, "C2": 0.45}),
        ):
            provider.vectors["alpha beta"] = vector
            with self.subTest(vector=vector):
                hits, total, _ = reader.search_page("alpha beta", provider)
                self.assertEqual(total, 2)
                for hit in hits:
                    self.assertAlmostEqual(hit.score, expected[hit.concept.code])
                    self.assertEqual(set(hit.score_components), {"bm25", "vector"})

    def test_a_filter_by_status_counts_and_pages_only_the_concepts_that_pass(self):
        rows = [concept(f"C{number}", "Kinase", conceptStatus="Retired") for number in range(1, 4)]
        activate_sample(
            self.local_index,
            [*rows, concept("C8", "Kinase", conceptStatus="retired"), concept("C9", "Kinase")],
        )
        search = self.context.index.search_page
        provider = self.context.embedding_provider
        hits, total, _ = search("Kinase", provider, 2, offset=2, retired_status="Retired")
        self.assertEqual(([(hit.concept.code, hit.rank) for hit in hits], total), ([("C3", 3)], 3))
        self.assertEqual(search("Kinase", provider, retired_status="Other")[:2], ([], 0))


class StoreBoundaryTest(ServerFixture):
    def test_the_store_of_an_earlier_version_stays_untouched_beside_the_new_one(self):
        old = self.settings.data_dir / "nci_si.sqlite3"
        old.write_bytes(b"schema 6")
        self.assertIsNone(self.context.index.get_active_manifest())
        invoke(self.context, "index_codes", ["C3262"])
        self.assertEqual(self.context.index.get_active_manifest().concept_count, 1)
        self.assertEqual(old.read_bytes(), b"schema 6")

    def test_a_store_that_cannot_be_used_stops_the_start_of_the_server(self):
        damaged = self.settings.data_dir / STORE_NAME
        damaged.write_bytes(b"not a database" * 100)
        for data_dir in (damaged, self.settings.data_dir):
            with self.subTest(data_dir=data_dir.name), self.assertRaises(IndexStorageError):
                Context(replace(self.settings, data_dir=data_dir))

    def test_before_the_first_build_every_read_says_there_is_no_index(self):
        self.assertEqual(self.context.index.get_concept_snapshot("C3262"), (None, None))
        self.assertEqual(invoke(self.context, "index_builds"), {"builds": []})
        for operation in ("search", "evaluate"):
            arguments = {"query": "tumor"} if operation == "search" else {}
            with self.subTest(operation=operation):
                error = invoke(self.context, operation, **arguments)["error"]
                self.assertEqual(error["code"], "internal_error")
                # A sample in a production directory would answer for the whole terminology.
                self.assertIn("`index-build` and `index-activate`", error["message"])
                self.assertIn("`index-sample` in a data directory of its own", error["message"])
        self.assertEqual(list(self.settings.data_dir.iterdir()), [])

    def test_a_replaced_build_expires_the_page_before_its_query_is_embedded(self):
        first = activate_sample(self.local_index, [concept("C1")])
        activate_sample(self.local_index, [concept("C1", version="26.07d")])
        with self.assertRaises(PlatformError) as caught:
            self.context.index.search_page(
                "query without a vector",
                PlaneProvider({}),
                requested_release="26.06e",
                build_id=first.build_id,
            )
        self.assertEqual(caught.exception.code, "cursor_expired")
        self.assertEqual(
            caught.exception.details, {"cursorRelease": "26.06e", "currentRelease": "26.07d"}
        )

    def test_an_activation_after_the_first_check_never_returns_the_other_builds_hits(self):
        find_page = SemanticIndex.search_page
        for version, pinned, code in (
            ("26.06e", True, "cursor_expired"),
            ("26.07d", False, "release_mismatch"),
        ):
            path = Path(self.enterContext(TemporaryDirectory()))
            index = open_test_index(path)
            first = activate_sample(index, [concept("C1", "Target")])
            other = inactive_build(index, [concept("C1", "Target", version=version)])

            def activate_first(*args, index=index, other=other, **kwargs):
                index.activate(other.build_id)
                return find_page(*args, **kwargs)

            with (
                self.subTest(code=code),
                patch.object(SemanticIndex, "search_page", activate_first),
                self.assertRaises(PlatformError) as caught,
            ):
                LocalIndexAdapter(path).search_page(
                    "Target",
                    HashingEmbeddingProvider(),
                    requested_release="26.06e",
                    build_id=first.build_id if pinned else None,
                )
            self.assertEqual(caught.exception.code, code)

    def test_evs_values_that_cannot_be_indexed_are_an_upstream_error(self):
        for field, value in (
            ("definitions", [{"definition": "nul\x00byte"}]),
            ("synonyms", [{"name": 7}]),
            ("conceptStatus", "nul\x00byte"),
            ("name", " "),
            ("name", "\u200b"),
        ):
            with self.subTest(field=field):
                self.evs.concepts["C3262"] = concept("C3262", "Neoplasm") | {field: value}
                error = invoke(self.context, "index_codes", ["C3262"])["error"]
                self.assertEqual(error["code"], "upstream_unavailable")
                self.assertIsNone(self.context.index.get_active_manifest())

    def test_a_store_of_another_format_asks_for_a_new_index(self):
        invoke(self.context, "index_codes", ["C3262"])
        with closing(sqlite3.connect(self.local_index.store.path)) as conn:
            conn.execute("PRAGMA user_version = 6")
        message = invoke(self.context, "search", "tumor")["error"]["message"]
        self.assertIn(f"Move `{STORE_NAME}` out of the data directory", message)
        self.assertNotIn(str(self.settings.data_dir), message)

    def test_a_build_of_another_word_rule_is_refused_until_it_is_rebuilt_from_the_store(self):
        old = activate_sample(self.local_index, [concept("C1", "Target")])

        def forget_the_word_rule(catalog):
            catalog["format"] = 1
            del catalog["builds"][old.build_id]["manifest"]["words"]

        rewrite_catalog(self.local_index, forget_the_word_rule)
        for mode in ("bm25", "vector", "hybrid"):
            with self.subTest(mode=mode):
                error = invoke(self.context, "search", "Target", mode=mode)["error"]
                self.assertEqual(error["code"], "internal_error")
                self.assertIn("another rule for words", error["message"])
                self.assertIn("`index-rebuild`", error["message"])
                self.assertNotIn("embed", error["message"])
        rebuilt = invoke(self.context, "index_rebuild", old.build_id)
        invoke(self.context, "index_activate", rebuilt["buildId"])
        (hit,) = invoke(self.context, "search", "Target")["hits"]
        self.assertEqual(hit["concept"]["code"], "C1")

    def test_a_text_the_engine_cannot_search_is_an_invalid_query(self):
        invoke(self.context, "index_codes", ["C3262"])
        for query in ("nul\x00byte", "x" * 10_001, "\u200b"):
            with self.subTest(length=len(query)):
                error = invoke(self.context, "search", query)["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertEqual(error["details"]["parameter"], "query")

    def test_a_sample_never_replaces_an_active_production_build(self):
        build = inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
        self.assertFalse(invoke(self.context, "index_builds")["builds"][0]["admitted"])
        with patch("nci_sip_mcp.indexing.production_set", return_value=judged("C1", "Target")):
            invoke(self.context, "evaluate", build.build_id)
        self.assertTrue(invoke(self.context, "index_builds")["builds"][0]["admitted"])
        invoke(self.context, "index_activate", build.build_id)
        error = invoke(self.context, "index_codes", ["C3262"])["error"]
        self.assertEqual(error["code"], "internal_error")
        self.assertIn(build.build_id, error["message"])
        self.assertEqual(self.context.index.get_active_manifest().build_id, build.build_id)

    def test_snapshot_returns_a_concept_when_stored_retrieval_time_is_unusable(self):
        """Given a stored concept has no usable retrieval time,
        When a caller reads it from IndexPort.get_concept_snapshot,
        Then date-only and offset-free times are omitted with a warning, while a zoned time
        remains available unchanged.

        A regression could drop usable concept data, expose an unusable value as provenance, or
        discard a valid time. Existing coverage does not distinguish calendar dates and naive
        datetimes from zoned timestamps; this exercises the real IndexPort.get_concept_snapshot
        boundary.
        """
        activate_sample(self.local_index, [concept("C1")])

        for case, stored_time, expected_time in (
            ("absent", None, None),
            ("empty string", "", None),
            ("JSON null", None, None),
            ("nontext", 123, None),
            ("invalid date", "not-a-date", None),
            ("date only", "2026-10-01", None),
            ("datetime without offset", "2026-10-01T12:30:00", None),
            ("zoned datetime", "2026-10-01T12:30:00+03:00", "2026-10-01T12:30:00+03:00"),
        ):
            with self.subTest(case=case):
                if case == "absent":
                    with (
                        closing(sqlite3.connect(self.local_index.store.path)) as connection,
                        connection,
                    ):
                        changed = connection.execute(
                            "UPDATE records SET payload = json_remove(payload, '$.retrievedAt') "
                            "WHERE key = ?",
                            ("C1",),
                        )
                    self.assertEqual(changed.rowcount, 1)
                else:
                    rewrite_payload(self.local_index, "C1", "$.retrievedAt", stored_time)

                manifest, cached = self.context.index.get_concept_snapshot("C1")

                self.assertIsNotNone(manifest)
                self.assertIsNotNone(cached)
                self.assertEqual((cached.code, cached.preferred_name), ("C1", "Concept C1"))
                self.assertEqual(cached.retrieved_at, expected_time)
                if expected_time is None:
                    self.assertIsInstance(cached.warning, str)
                    self.assertTrue(cached.warning.strip())
                else:
                    self.assertIsNone(cached.warning)
                with correlated():
                    result = cached.to_dict(None)
                if expected_time is None:
                    self.assertNotIn("retrievedAt", result["provenance"])
                    self.assertIsInstance(result["warning"], str)
                    self.assertTrue(result["warning"].strip())
                else:
                    self.assertEqual(result["provenance"]["retrievedAt"], expected_time)
                    self.assertNotIn("warning", result)

    def test_a_payload_of_another_concept_is_refused_instead_of_answering_for_the_code(self):
        activate_sample(self.local_index, [concept("C1", "Target")])
        rewrite_payload(self.local_index, "C1", "$.raw.code", "C2")
        self.evs.errors["get_concept"] = UpstreamUnavailableError("EVS is down")
        for operation, arguments in (("lookup", ["C1"]), ("search", ["Target"])):
            with self.subTest(operation=operation):
                result = invoke(self.context, operation, *arguments)
                self.assertEqual(result["error"]["code"], "internal_error", result)
                self.assertIn("does not match", result["error"]["message"])

    def test_a_model_mismatch_does_not_expose_the_packages_details(self):
        path = Path(self.enterContext(TemporaryDirectory()))
        private = PlaneProvider({"Target": [1, 0]})
        private.model = "/srv/private/model"
        activate_sample(open_test_index(path, private), [concept("C1", "Target")])
        self.context.index = LocalIndexAdapter(path)
        error = invoke(self.context, "search", "Target")["error"]
        self.assertEqual(set(error), {"code", "message", "correlationId"})
        self.assertTrue(
            error["message"].startswith(
                "The index was embedded with another model than the configured one. "
            ),
            error,
        )


class IndexEventTest(ServerFixture):
    def test_events_keep_the_servers_field_names_and_no_exception_text(self):
        logging.disable(logging.NOTSET)
        with captured() as stream:
            index_event("index_activated", {"build_id": "b", "releases": {"ncit": "26.06e"}})
            index_event("index_embedding_progress", {"build_id": "b", "records": 1024})
            index_event(
                "index_build_removal_pending", {"build_ids": ["b"], "reasons": ["/private/path"]}
            )
        (activated,) = records(stream, "index_activated")
        (progress,) = records(stream, "index_embedding_progress")
        (pending,) = records(stream, "index_build_removal_pending")
        self.assertEqual((activated["level"], activated["release"]), ("INFO", "26.06e"))
        self.assertEqual(progress["concepts"], 1024)
        self.assertEqual((pending["level"], pending["build_ids"]), ("WARNING", ["b"]))
        self.assertNotIn("/private/path", json.dumps(pending))

    def test_events_an_operator_must_act_on_are_warnings(self):
        logging.disable(logging.NOTSET)
        for name in (
            "index_build_unfinished",
            "index_evaluation_regressed",
            "index_store_at_risk",
        ):
            with self.subTest(name=name), captured() as stream:
                index_event(name, {"build_id": "b", "reason": "/private/path"})
                (event,) = records(stream, name)
                self.assertEqual((event["level"], "reason" in event), ("WARNING", False))
