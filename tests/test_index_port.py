"""MCP read-side validation, projection and serialized operator boundaries."""

import json
import unittest
from dataclasses import replace
from unittest.mock import create_autospec, patch

from fakes import FakeIndex
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.errors import InputValidationError
from nci_sip_mcp.evs import normalize_concept
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.index_adapter import IndexReleaseError, LocalIndexAdapter
from nci_sip_mcp.indexing import LocalIndex, stored_concept
from nci_sip_mcp.invocation import IndexCompatibilityError
from nci_sip_mcp.models import IndexManifest, SearchHit
from nci_sip_mcp.registry import invoke
from test_server import MORPHOLOGY, NEOPLASM, ServerFixture

NCIT_RECOVERY = "Select a compatible NCIt snapshot or supply the correct NCIt data directory."


class ReleaseErrorProjectionTest(unittest.TestCase):
    def test_unrecognized_local_release_error_propagates_unchanged(self):
        error = IndexReleaseError("26.08d", "26.06e")
        error.details["served"] = ["26.06e", "26.07d"]
        local = create_autospec(LocalIndex, instance=True, spec_set=True)
        local.search_page.side_effect = error
        adapter = LocalIndexAdapter(local)

        with self.assertRaises(IndexReleaseError) as caught:
            adapter.search_page("Neoplasm", HashingEmbeddingProvider(), requested_release="26.08d")

        self.assertIs(caught.exception, error)
        self.assertEqual(
            caught.exception.details,
            {"requested": "26.08d", "served": ["26.06e", "26.07d"], "source": "index"},
        )


class ReadPortTest(ServerFixture):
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

    def test_manifest_mismatch_and_legacy_capability_keep_exact_errors(self):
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
        manifest = self.local_index.get_active_manifest()
        with self.local_index._connect() as connection:
            connection.execute(
                "UPDATE manifests SET payload = ?",
                (json.dumps(replace(manifest, needs_rebuild=True).to_dict()),),
            )
        result = invoke(self.context, "search", query="Neoplasm")["error"]
        self.assertEqual(
            (result["code"], result["message"]),
            (
                "capability_unavailable",
                (
                    "Run index-rebuild with this build id, then index-activate, "
                    "to enable field search."
                ),
            ),
        )
        self.assertNotIn("details", result)
        update = invoke(self.context, "index_codes", ["C4741"])["error"]
        self.assertEqual(
            (update["code"], update["message"]),
            (
                "capability_unavailable",
                "Run index-rebuild before updating a legacy sample.",
            ),
        )

    def test_a_release_that_only_the_kept_build_holds_is_refused(self):
        kept = self.local_index.upsert_concepts(
            [stored_concept(NEOPLASM, None)], None, self.context.embedding_provider
        )
        newer = self.local_index.build(
            [stored_concept(NEOPLASM | {"version": "26.07d"}, None)],
            None,
            self.context.embedding_provider,
        )
        self.local_index.activate(newer.build_id)
        self.assertIn(kept.build_id, [build.build_id for build in self.local_index.list_builds()])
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

    def test_a_legacy_mixed_concept_is_not_served_under_an_ncit_manifest(self):
        active = self.local_index.upsert_concepts(
            [stored_concept(NEOPLASM, None)], None, self.context.embedding_provider
        )
        with self.local_index._connect() as conn:
            conn.execute(
                "UPDATE concepts SET payload=json_set(payload, '$.terminology', ?) "
                "WHERE build_id=?",
                ("other", active.build_id),
            )
        self.evs.errors["get_concept"] = UpstreamUnavailableError("offline")
        for operation, arguments in (
            ("lookup", {"code": "C3262"}),
            ("search_concepts", {"query": "neoplasm", "mode": "semantic", "terminology": "ncit"}),
        ):
            with self.subTest(operation=operation):
                result = invoke(self.context, operation, **arguments)
                self.assertIn("error", result)
                self.assertEqual(result["error"]["code"], "internal_error")

    def test_mcp_indexed_modes_refuse_conflicting_raw_identity(self):
        hit = stored_concept(NEOPLASM, None)
        off_page = stored_concept(MORPHOLOGY, None)
        for field, value in (
            ("terminology", "other"),
            ("version", "26.07b"),
            ("terminology", None),
            ("version", None),
        ):
            build = self.local_index.build([hit, off_page], None, self.context.embedding_provider)
            self.local_index.activate(build.build_id)
            # Emulate an older writer's active build before the first serving read.
            with self.local_index._connect() as conn:
                conn.execute(
                    "UPDATE concepts SET payload=json_set(payload, ?, ?) "
                    "WHERE build_id=? AND code=?",
                    (f"$.raw.{field}", value, build.build_id, off_page.code),
                )
            for mode in ("semantic", "hybrid"):
                with self.subTest(field=field, mode=mode):
                    failed, result = self.call(
                        "search_concepts",
                        terminology="ncit",
                        release="26.06e",
                        mode=mode,
                        query="Neoplasm",
                        limit=1,
                    )
                    self.assertTrue(failed, result)
                    self.assertEqual(result["error"]["code"], "internal_error")
                    self.assertTrue(result["error"]["message"].endswith(NCIT_RECOVERY))

    def test_mcp_search_maps_missing_raw_terminology_without_backfilling(self):
        record = stored_concept(NEOPLASM, None)
        raw = {key: value for key, value in record.raw.items() if key != "terminology"}
        self.local_index.upsert_concepts(
            [replace(record, raw=raw)], None, self.context.embedding_provider
        )
        call = self.session(
            lambda client: client.call_tool(
                "search_concepts",
                {
                    "terminology": "ncit",
                    "release": "26.06e",
                    "mode": "semantic",
                    "query": "Neoplasm",
                },
            )
        )

        self.assertTrue(call.is_error)
        text = call.content[0].text
        self.assertTrue(text.startswith("{"), text)
        error = json.loads(text)["error"]
        self.assertEqual(error["code"], "internal_error")
        self.assertTrue(error["message"].endswith(NCIT_RECOVERY))

    def test_manifest_refuses_a_mixed_snapshot(self):
        self.local_index.upsert_concepts(
            [stored_concept(raw, None) for raw in (NEOPLASM, MORPHOLOGY)],
            None,
            self.context.embedding_provider,
        )
        with self.local_index._connect() as conn:
            conn.execute(
                "UPDATE concepts SET payload=json_set(payload, '$.release_version', 'other') "
                "WHERE code=?",
                (MORPHOLOGY["code"],),
            )

        result = invoke(self.context, "index_resource", release="26.06e")

        self.assertIn("error", result)
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertTrue(result["error"]["message"].endswith(NCIT_RECOVERY))

    def test_indexed_search_allows_an_omitted_raw_version(self):
        record = stored_concept(NEOPLASM, None)
        raw = {key: value for key, value in record.raw.items() if key != "version"}
        self.local_index.upsert_concepts(
            [replace(record, raw=raw)],
            None,
            self.context.embedding_provider,
        )

        result = invoke(
            self.context,
            "search_concepts",
            terminology="ncit",
            mode="semantic",
            query="neoplasm",
        )

        item = result["results"][0]["concept"]
        self.assertEqual(
            (item["code"], item["provenance"]["release"]["identifier"]), ("C3262", "26.06e")
        )

    def test_mcp_search_refuses_a_mixed_snapshot_even_when_the_first_hit_is_ncit(self):
        build = self.local_index.upsert_concepts(
            [stored_concept(raw, None) for raw in (NEOPLASM, MORPHOLOGY)],
            None,
            self.context.embedding_provider,
        )
        with self.local_index._connect() as conn:
            conn.execute(
                "UPDATE concepts SET payload=json_set(payload, '$.terminology', 'other') "
                "WHERE build_id=? AND code=?",
                (build.build_id, MORPHOLOGY["code"]),
            )

        failed, result = self.call(
            "search_concepts",
            terminology="ncit",
            release="26.06e",
            mode="semantic",
            query="Neoplasm",
            limit=1,
        )

        self.assertTrue(failed, result)
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertTrue(result["error"]["message"].endswith(NCIT_RECOVERY))


class ForeignSourceReadTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.local_index.upsert_concepts(
            [stored_concept(NEOPLASM | {"terminology": "other"}, None)],
            None,
            self.context.embedding_provider,
        )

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
        self.local_index.upsert_concepts(
            [stored_concept(NEOPLASM | {"terminology": "other", "version": "26.07b"}, None)],
            None,
            self.context.embedding_provider,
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
