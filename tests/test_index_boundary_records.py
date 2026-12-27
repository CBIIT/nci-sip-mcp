"""Caller-visible records crossing the read and local-operator boundaries."""

import logging
from dataclasses import replace
from unittest.mock import patch

from fakes import captured, concept, release
from nci_sip_mcp.errors import InputValidationError
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.indexing import (
    evaluate_retrieval,
    evaluation,
    evaluation_options,
    evaluation_sets,
    full_build,
    open_index,
)
from nci_sip_mcp.registry import invoke
from test_indexing import fixture_calibration
from test_server import ServerFixture


class IndexBoundaryRecordsTest(ServerFixture):
    def test_search_preserves_name_and_definition_scores(self):
        rows = [
            concept("C1", "Neoplasm"),
            concept("C2", "Other", definitions=[{"definition": "Neoplasm"}]),
        ]
        self.evs.concepts = {row["code"]: row for row in rows}
        invoke(self.context, "index_codes", ["C1", "C2"])
        result = invoke(self.context, "search", query="Neoplasm", mode="bm25")
        self.assertEqual(
            [
                (hit["concept"]["code"], hit["matched_on"], hit["score_components"])
                for hit in result["hits"]
            ],
            [
                ("C1", "name", {"bm25": 1.0, "vector": 0.0}),
                ("C2", "definition", {"bm25": 1.0, "vector": 0.0}),
            ],
        )

    def test_sample_replacement_and_operator_activation_emit_info_records(self):
        with captured(), self.assertLogs("nci_sip_mcp.index", level="INFO") as logs:
            invoke(self.context, "index_codes", ["C3262"])
            first = self.local_index.get_active_manifest()
            self.evs.release = release("26.07d", "2026-07-27")
            self.evs.concepts = {"C3262": concept("C3262", version="26.07d")}
            invoke(self.context, "index_codes", ["C3262"])
            second = self.local_index.get_active_manifest()
            restored = invoke(self.context, "index_activate", build_id=first.build_id)
        self.assertEqual(restored["buildId"], first.build_id)
        self.assertEqual(
            [
                (
                    row.levelno,
                    row.structured["event"],
                    row.structured["build_id"],
                    row.structured["release"],
                )
                for row in logs.records
            ],
            [
                (logging.INFO, "index_activated", first.build_id, "26.06e"),
                (logging.INFO, "index_activated", second.build_id, "26.07d"),
                (logging.INFO, "index_activated", first.build_id, "26.06e"),
            ],
        )

    def assert_cached_date(self, version, date):
        self.evs.errors["get_concept"] = UpstreamUnavailableError("offline")
        lookup = invoke(self.context, "lookup", code="C3262")
        search = invoke(self.context, "search", query="Neoplasm", mode="bm25")
        expected = {"terminology": "ncit", "identifier": version, "date": date}
        for reader, result in (("lookup", lookup), ("search", search["hits"][0]["concept"])):
            with self.subTest(reader=reader):
                self.assertEqual(result["provenance"]["release"], expected)

    def test_sample_and_full_builds_keep_recorded_release_dates_in_cached_reads(self):
        invoke(self.context, "index_codes", ["C3262"])
        with self.subTest(build="sample"):
            self.assert_cached_date("26.06e", "2026-06-29")

        # A distinct release exposes reads that accidentally keep using the sample.
        self.evs.release = release("26.07d", "2026-07-27")
        row = concept("C3262", "Neoplasm", version="26.07d")
        with patch.object(self.evs, "get_index_page", return_value=(1, [row]), create=True):
            built, _ = full_build(self.context, self.evs.release)
        evaluation.evaluate_build(
            self.local_index,
            self.context.embedding_provider,
            replace(fixture_calibration("C3262", "Neoplasm"), release="26.07d"),
            built.build_id,
        )
        invoke(self.context, "index_activate", build_id=built.build_id)
        with self.subTest(build="full"):
            self.assert_cached_date("26.07d", "2026-07-27")

    def test_evaluation_uses_the_index_limit_and_reports_invalid_search_parameters(self):
        invoke(self.context, "index_codes", ["C3262"])
        index = open_index(self.settings.data_dir)
        queries = [evaluation_sets.GoldQuery("Neoplasm", ("C3262",))]
        result = evaluate_retrieval(
            index,
            self.context.embedding_provider,
            queries,
            options=evaluation_options(["bm25"], 1000),
        )
        self.assertEqual(result[0].per_query[0].ranked_codes, ("C3262",))
        invalid = (
            ("limit", "Search limit must be between 1 and 1000", queries, ["bm25"], 1001),
            ("mode", "Search mode must be one of: bm25, hybrid, vector", queries, ["other"], 10),
            (
                "query",
                "Search query must not be blank",
                [evaluation_sets.GoldQuery(" ", ("C3262",))],
                ["bm25"],
                10,
            ),
        )
        for parameter, message, gold, modes, limit in invalid:
            with (
                self.subTest(parameter=parameter),
                self.assertRaises(InputValidationError) as caught,
            ):
                evaluate_retrieval(
                    index,
                    self.context.embedding_provider,
                    gold,
                    options=evaluation_options(modes, limit),
                )
            self.assertEqual(str(caught.exception), message)
            self.assertEqual(caught.exception.details, {"parameter": parameter, "reason": message})
