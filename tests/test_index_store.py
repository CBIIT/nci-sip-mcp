"""What this server promises callers over the package's store: texts, scores, filters, events."""

import json
import logging
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from index_cases import activate_sample, inactive_build, judged, open_test_index, rewrite_payload

from fakes import captured, concept, records
from nci_sip_mcp.context import Context, EmbeddingProvider
from nci_sip_mcp.errors import PlatformError
from nci_sip_mcp.index_adapter import STORE_NAME, LocalIndexAdapter, index_event
from nci_sip_mcp.invocation import IndexCompatibilityError, IndexStorageError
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
                self.assertIn("Build the index with `index-sample` first.", error["message"])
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

    def test_a_text_the_engine_cannot_search_is_an_invalid_query(self):
        invoke(self.context, "index_codes", ["C3262"])
        for query in ("nul\x00byte", "x" * 10_001):
            with self.subTest(length=len(query)):
                error = invoke(self.context, "search", query)["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertEqual(error["details"]["parameter"], "query")

    def test_a_sample_never_replaces_an_active_production_build(self):
        build = inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
        self.local_index.evaluate(build.build_id, judged("C1", "Target"))
        invoke(self.context, "index_activate", build.build_id)
        error = invoke(self.context, "index_codes", ["C3262"])["error"]
        self.assertEqual(error["code"], "internal_error")
        self.assertIn(build.build_id, error["message"])
        self.assertEqual(self.context.index.get_active_manifest().build_id, build.build_id)

    def test_a_payload_this_server_did_not_write_is_refused(self):
        activate_sample(self.local_index, [concept("C1")])
        rewrite_payload(self.local_index, "C1", "$.retrievedAt", None)
        with self.assertRaisesRegex(IndexCompatibilityError, "not written by this server"):
            self.context.index.get_concept_snapshot("C1")

    def test_a_model_mismatch_does_not_expose_the_packages_details(self):
        path = Path(self.enterContext(TemporaryDirectory()))
        activate_sample(
            open_test_index(path, PlaneProvider({"Target": [1, 0]})), [concept("C1", "Target")]
        )
        self.context.index = LocalIndexAdapter(path)
        error = invoke(self.context, "search", "Target")["error"]
        self.assertEqual(set(error), {"code", "message", "correlationId"})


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
