"""MCP read-side validation, projection and serialized operator boundaries."""

from dataclasses import replace
from unittest.mock import patch

from index_cases import activate_sample, build_ids, inactive_build, rewrite_payload

from fakes import FakeIndex, concept, terminology_row
from nci_sip_mcp.errors import InputValidationError
from nci_sip_mcp.evs import normalize_concept
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.invocation import IndexCompatibilityError
from nci_sip_mcp.models import IndexManifest, SearchHit
from nci_sip_mcp.registry import invoke
from test_server import NEOPLASM, ServerFixture

NCIT_RECOVERY = "Select a compatible NCIt snapshot or supply the correct NCIt data directory."
RETIREMENT_WARNING = "Stored retirement status conflicts with the retired-only filter."
RETRIEVAL_TIME_WARNING = (
    "The stored retrieval time is missing, blank, or invalid; no time was substituted."
)


class ReadPortTest(ServerFixture):
    def test_indexed_retired_search_warns_on_only_the_contradictory_record(self):
        """Given ten indexed retired matches, search returns all ten and warns only on the bad one.

        A regression that turns one inconsistent record into a page-wide internal error, or
        silently changes its active/status values, violates the caller contract. Existing coverage
        only checks that a single contradictory record errors; this MCP tool boundary must preserve
        the rest of a retired-only page and its totalKnown count.
        """
        codes = [f"C{number}" for number in range(1000, 1010)]
        self.evs.concepts = {
            code: concept(
                code,
                "Neoplasm",
                active=(code == codes[0]),
                conceptStatus="Retired_Concept",
            )
            for code in codes
        }
        self.evs.rows = [
            terminology_row()
            | {
                "metadata": {
                    "retiredStatusValue": "Retired_Concept",
                    "conceptStatuses": ["Retired_Concept"],
                }
            }
        ]
        indexed = invoke(self.context, "index_codes", codes)
        self.assertEqual(indexed["concepts"], 10)

        failed, result = self.call(
            "search_concepts", query="Neoplasm", mode="semantic", retired="only", limit=10
        )

        self.assertFalse(failed, result)
        self.assertEqual(result["totalKnown"], 10)
        self.assertEqual(len(result["results"]), 10)
        by_code = {hit["concept"]["code"]: hit["concept"] for hit in result["results"]}
        self.assertEqual(set(by_code), set(codes))
        self.assertEqual(
            (by_code[codes[0]]["active"], by_code[codes[0]]["status"]),
            (True, "Retired_Concept"),
        )
        self.assertEqual(by_code[codes[0]]["warning"], RETIREMENT_WARNING)
        for code in codes[1:]:
            with self.subTest(code=code):
                self.assertEqual(
                    (by_code[code]["active"], by_code[code]["status"]),
                    (False, "Retired_Concept"),
                )
                self.assertNotIn("warning", by_code[code])

    def test_indexed_search_warns_on_a_blank_retrieval_time_without_losing_the_page(self):
        """Given a ten-record indexed page with one blank timestamp, only that item omits it.

        A regression that rejects the entire page or fills the missing time with the current
        request time loses stored-record fidelity. Existing coverage checks only nonblank indexed
        provenance; this MCP search boundary must preserve all results and totalKnown.
        """
        codes = [f"C{number}" for number in range(2000, 2010)]
        self.evs.concepts = {code: concept(code, "Neoplasm") for code in codes}
        indexed = invoke(self.context, "index_codes", codes)
        self.assertEqual(indexed["concepts"], 10)
        rewrite_payload(self.local_index, codes[0], "$.retrievedAt", "")

        failed, result = self.call("search_concepts", query="Neoplasm", mode="semantic", limit=10)

        self.assertFalse(failed, result)
        self.assertEqual(result["totalKnown"], 10)
        self.assertEqual(len(result["results"]), 10)
        by_code = {hit["concept"]["code"]: hit["concept"] for hit in result["results"]}
        self.assertEqual(set(by_code), set(codes))
        self.assertNotIn("retrievedAt", by_code[codes[0]]["provenance"])
        self.assertEqual(by_code[codes[0]]["warning"], RETRIEVAL_TIME_WARNING)
        for code in codes[1:]:
            with self.subTest(code=code):
                self.assertTrue(by_code[code]["provenance"]["retrievedAt"])
                self.assertNotIn("warning", by_code[code])

    def test_local_read_adapter_preserves_validation_and_normalization(self):
        invoke(self.context, "index_codes", ["C3262"])
        defaults = {"query": "Neoplasm", "limit": 1, "mode": "bm25"}
        cases = [
            ("query", " ", "Search query must not be blank"),
            ("limit", 0, "Search limit must be between 1 and 1000"),
            ("limit", 1001, "Search limit must be between 1 and 1000"),
            ("mode", "unknown", "Search mode must be one of: bm25, hybrid, vector"),
        ]
        for field, value, message in cases:
            with (
                self.subTest(field=field, value=value),
                self.assertRaises(InputValidationError) as caught,
            ):
                self.context.index.search_page(
                    embedding_provider=self.context.embedding_provider,
                    **(defaults | {field: value}),
                )
            self.assertEqual(str(caught.exception), message)
            self.assertEqual(caught.exception.details, {"parameter": field, "reason": message})
        for limit in (1, 1000):
            hits, total, _ = self.context.index.search_page(
                "  Neoplasm  ", self.context.embedding_provider, limit=limit, mode="BM25"
            )
            self.assertEqual(([hit.concept.code for hit in hits], total), (["C3262"], 1))

    def test_a_manifest_of_another_release_is_refused_with_both_releases(self):
        invoke(self.context, "index_codes", ["C3262"])
        mismatch = invoke(self.context, "index_resource", release="26.07d")["error"]
        self.assertEqual(
            (mismatch["code"], mismatch["message"], mismatch["details"]),
            (
                "release_mismatch",
                "The index holds another release. Rebuild it for the requested release.",
                {"requested": "26.07d", "served": ["26.06e"], "source": "index"},
            ),
        )

    def test_a_release_that_only_the_kept_build_holds_is_refused(self):
        kept = activate_sample(self.local_index, [NEOPLASM])
        newer = inactive_build(self.local_index, [NEOPLASM | {"version": "26.07d"}])
        self.local_index.activate(newer.build_id)
        self.assertIn(kept.build_id, build_ids(self.local_index))
        for mode in ("semantic", "hybrid"):
            with self.subTest(mode=mode):
                result = invoke(
                    self.context,
                    "search_concepts",
                    terminology="ncit",
                    release="26.06e",
                    mode=mode,
                    query="Neoplasm",
                )
                self.assertIn("error", result)
                self.assertEqual(result["error"]["code"], "release_mismatch")
                self.assertEqual(
                    result["error"]["details"],
                    {"requested": "26.06e", "served": ["26.07d"], "source": "index"},
                )

    def test_registry_reads_in_memory_snapshots_without_operator_methods(self):
        manifest = IndexManifest(
            "ncit",
            "26.06e",
            "2026-06-29",
            "hashing",
            "hashing-128",
            1,
            "2026-06-29T00:00:00Z",
            embedding_dimensions=None,
            build_id="a" * 32,
        )
        concept = normalize_concept(NEOPLASM, "2026-06-29", "active_cache", manifest.built_at)
        self.context.index = FakeIndex(manifest, [SearchHit(concept, 0.75, 1, "name")])
        result = invoke(
            self.context, "search_concepts", terminology="ncit", query="tumor", mode="semantic"
        )
        self.assertEqual(result["totalKnown"], 1)
        self.assertEqual(result["results"][0]["score"], 0.75)
        self.assertEqual(result["results"][0]["concept"]["code"], "C3262")
        self.assertEqual(
            result["results"][0]["concept"]["provenance"]["retrievedAt"], "2026-06-29T00:00:00Z"
        )
        resource = invoke(self.context, "index_resource", release="26.06e")
        self.assertEqual(resource["builtAt"], "2026-06-29T00:00:00Z")
        self.evs.errors["get_concept"] = UpstreamUnavailableError("offline")
        cached = invoke(self.context, "lookup", code="C3262")
        self.assertEqual(cached["preferred_name"], "Neoplasm")
        self.assertEqual(cached["provenance"]["source"], "evs_index")
        self.context.index = FakeIndex(replace(manifest, concept_count=0), [])
        empty = invoke(self.context, "search", query="missing")
        self.assertEqual(empty["hits"], [])
        self.assertEqual(empty["provenance"]["release"]["identifier"], "26.06e")

    def test_cli_search_reports_both_sides_of_the_page_bound(self):
        invoke(self.context, "index_codes", ["C3262", "C4741"])
        limited = invoke(self.context, "search", query="tumor", limit=1)
        self.assertEqual(len(limited["hits"]), 1)
        self.assertEqual(
            limited["truncation"],
            {
                "occurred": True,
                "bound": "results",
                "limit": 1,
                "reached": 1,
                "omitted": 1,
                "exact": True,
            },
        )
        complete = invoke(self.context, "search", query="tumor", limit=2)
        self.assertEqual(complete["truncation"], {"occurred": False})
        self.assertEqual(len(complete["hits"]), 2)

    def test_public_manifest_excludes_operator_state(self):
        invoke(self.context, "index_codes", ["C3262"])
        public = invoke(self.context, "index_resource", release="26.06e")
        self.assertEqual(
            set(public),
            {"terminology", "version", "concepts", "embedding", "builtAt", "provenance"},
        )
        self.assertEqual(
            public["embedding"], {"provider": "hashing", "model": "hashing-128", "dimensions": 128}
        )

    def shown_model(self, model):
        with patch.object(self.context.embedding_provider, "model", model):
            invoke(self.context, "index_codes", ["C3262"])
            return invoke(self.context, "index_resource", release="26.06e")["embedding"]["model"]

    def test_public_manifest_names_a_local_model_without_its_directory(self):
        self.assertEqual(self.shown_model("/private/operator/models/local-model"), "local-model")

    def test_public_manifest_names_a_model_given_by_relative_path_without_its_directory(self):
        self.assertEqual(self.shown_model("./operator/local-model"), "local-model")

    def test_public_manifest_names_a_model_given_by_home_path_without_its_directory(self):
        self.assertEqual(self.shown_model("~/operator/local-model"), "local-model")

    def test_public_manifest_names_a_model_in_a_deeper_folder_without_its_directory(self):
        self.assertEqual(self.shown_model("models/private/local-model"), "local-model")

    def test_public_manifest_keeps_the_full_name_of_a_published_model(self):
        self.assertEqual(self.shown_model("organisation/hub-model"), "organisation/hub-model")

    def test_a_stored_payload_of_another_identity_is_never_served(self):
        for field, value in (
            ("terminology", "other"),
            ("version", "26.07b"),
            ("terminology", None),
            ("version", None),
        ):
            activate_sample(self.local_index, [NEOPLASM])
            rewrite_payload(self.local_index, "C3262", f"$.raw.{field}", value)
            self.evs.errors["get_concept"] = UpstreamUnavailableError("offline")
            for operation, arguments in (
                ("lookup", {"code": "C3262"}),
                ("search_concepts", {"terminology": "ncit", "mode": "semantic", "query": "tumor"}),
                ("search_concepts", {"terminology": "ncit", "mode": "hybrid", "query": "tumor"}),
            ):
                with self.subTest(field=field, value=value, operation=operation):
                    result = invoke(self.context, operation, **arguments)
                    self.assertIn("error", result)
                    self.assertEqual(result["error"]["code"], "internal_error")
                    self.assertTrue(result["error"]["message"].endswith(NCIT_RECOVERY))


class ForeignSourceReadTest(ServerFixture):
    def setUp(self):
        super().setUp()
        activate_sample(self.local_index, [NEOPLASM | {"terminology": "other"}])

    def test_mcp_semantic_search_refuses_a_foreign_source_at_the_selected_version(self):
        failed, result = self.call(
            "search_concepts", terminology="ncit", release="26.06e", mode="semantic", query="tumor"
        )
        self.assertTrue(failed, result)
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertTrue(result["error"]["message"].endswith(NCIT_RECOVERY))

    def test_foreign_source_is_refused_for_manifest_lookup_and_empty_search(self):
        self.evs.errors["get_concept"] = UpstreamUnavailableError("offline")
        for operation, arguments in (
            ("index_resource", {"release": "26.06e"}),
            ("lookup", {"code": "C3262"}),
            ("search", {"query": "no-match-here", "mode": "bm25"}),
        ):
            with self.subTest(operation=operation):
                result = invoke(self.context, operation, **arguments)
                self.assertIn("error", result)
                self.assertEqual(result["error"]["code"], "internal_error")

    def test_foreign_version_is_not_advertised_as_an_ncit_release_mismatch(self):
        activate_sample(
            self.local_index, [NEOPLASM | {"terminology": "other", "version": "26.07b"}]
        )

        failed, result = self.call(
            "search_concepts", terminology="ncit", release="26.06e", mode="semantic", query="tumor"
        )

        self.assertTrue(failed, result)
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertNotIn("details", result["error"])

    def test_readiness_verification_refuses_a_foreign_source(self):
        with self.assertRaises(IndexCompatibilityError):
            self.context.index.verify_active(self.context.embedding_provider)
