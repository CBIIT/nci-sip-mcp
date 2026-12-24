"""CI exercises real ranking and reporting, without claiming semantic quality from hashing."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from index_cases import activate_sample, inactive_build, judged, open_test_index

from fakes import concept
from nci_sip_mcp.index_adapter import RANKING
from nci_sip_mcp.indexing import PROFILE, production_set
from nci_sip_mcp.invocation import IndexEvaluationError
from nci_sip_mcp.registry import invoke
from test_server import ServerFixture

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/evaluation"


def recorded_sample():
    rows = [
        json.loads(path.read_text())["response"]["body"]
        for path in sorted((ROOT / "acceptance/fixtures/recorded/evs/concepts").glob("*.json"))
    ]
    return rows + [
        json.loads((FIXTURES / f"{code}.json").read_text())["body"]
        for code in ("C40704", "C116938")
    ]


class ShippedEvaluationSetTest(unittest.TestCase):
    def test_shipped_floors_use_the_full_corpus_measurement_and_agreed_margins(self):
        shipped = production_set()
        evidence = json.loads((ROOT / "docs/evaluation/ncit-26.11e-sapbert-v1.json").read_text())
        measured = {row["mode"]: row["mean_reciprocal_rank"] for row in evidence["results"]}
        self.assertEqual(
            (shipped.releases, shipped.test_only, len(shipped.judgments)),
            ({"ncit": ("26.11e",)}, False, 12),
        )
        self.assertEqual(
            [
                (judgment.query, [record.key for record in judgment.expected])
                for judgment in shipped.judgments
            ],
            [
                (query["query"], query["expected_codes"])
                for query in evidence["results"][0]["per_query"]
            ],
        )
        self.assertEqual(
            (shipped.vector.hit_at_5, shipped.vector.mrr_at_10),
            (10 / 12, measured["vector"] - 0.05),
        )
        self.assertEqual(
            (shipped.hybrid.hit_at_5, shipped.hybrid.mrr_at_10),
            (11 / 12, measured["hybrid"] - 0.05),
        )

    def test_shipped_set_is_bound_to_the_texts_and_weights_this_server_uses(self):
        shipped = production_set()
        store = open_test_index(ROOT / "absent").store
        self.assertEqual(shipped.profile, PROFILE.digest)
        self.assertEqual(shipped.ranking, RANKING.identity(store.ranking))


class RecordedEvaluationTest(unittest.TestCase):
    def test_recorded_sample_passes_the_gate_and_only_then_activates(self):
        questions = json.loads((FIXTURES / "test-only-v1.json").read_text())
        index = open_test_index(Path(self.enterContext(TemporaryDirectory())))
        candidate = inactive_build(index, recorded_sample(), kind="production")
        # Includes 19 cohort descendants and two source-specific status/history concepts.
        self.assertEqual(candidate.counts.records, 167)
        with self.assertRaises(IndexEvaluationError):
            index.activate(candidate.build_id)

        # A test-only set measures a production build and never admits it.
        measured = index.evaluate(
            candidate.build_id, judged("", "", "26.09d", test_only=True, **questions)
        )
        self.assertFalse(measured["passed"])
        with self.assertRaises(IndexEvaluationError):
            index.activate(candidate.build_id)

        report = index.evaluate(candidate.build_id, judged("", "", "26.09d", **questions))
        self.assertTrue(report["passed"])
        self.assertEqual(report["missing"], {"count": 0, "records": []})
        self.assertIsNone(index.get_active_manifest())
        self.assertEqual(index.activate(candidate.build_id).manifest.build_id, candidate.build_id)
        words = report["results"]["lexical"]
        self.assertEqual(
            (words["hit_at_1"], words["hit_at_5"], words["mrr_at_10"]), (11 / 12, 11 / 12, 11 / 12)
        )
        for mode, result in report["results"].items():
            for query in result["queries"]:
                if query["category"] == "preferred-name":
                    with self.subTest(mode=mode, query=query["query"]):
                        self.assertEqual(query["first_expected_rank"], 1)


class SampleMeasurementTest(ServerFixture):
    def test_a_sample_is_measured_with_the_shipped_questions_without_the_gate(self):
        sample = activate_sample(self.local_index, [concept("C3262", "Neoplasm")])
        result = invoke(self.context, "evaluate")
        self.assertEqual(result["build_id"], sample.build_id)
        self.assertEqual(result["set"]["version"], production_set().version)
        self.assertFalse(result["gate_applies"])
        self.assertTrue({"passed", "floors", "score"}.isdisjoint(result))
        self.assertEqual(set(result["results"]), {"lexical", "vector", "hybrid"})
        self.assertNotIn({"source": "ncit", "key": "C3262"}, result["missing"]["records"])
        self.assertIn({"source": "ncit", "key": "C4817"}, result["missing"]["records"])
        (listed,) = invoke(self.context, "index_builds")["builds"]
        self.assertIsNone(listed["evaluation_report"])
