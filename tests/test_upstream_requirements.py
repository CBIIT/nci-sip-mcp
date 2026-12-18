"""Packages preserve observed evidence and never qualify a merely unrun live test."""

import copy
import inspect
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from scripts import upstream_requirements as packages

from nci_sip_mcp.registry import SPECS
from nci_sip_mcp.ssis import SSISClient

SSIS_REGISTER = packages.ROOT / packages.DIRECTORY / "ssis-queries.yaml"


def report(mode):
    return {
        "mode": mode,
        "suite": {"digest": "measured-suite"},
        "tools": {"lookup": {"outcome": "PASS"}},
        "tests": {
            f"tests/test_example.py::test_lookup[{name}]": {
                "tool": "lookup",
                "outcome": "passed" if mode == "fixture" else "not_live",
            }
            for name in ("one", "two")
        },
        "failed_gates": [],
        "unrun_gates": [],
    }


def catalogue():
    return {
        "live_failures": {},
        "entries": [
            {
                "id": "lookup-pin",
                "team": "evs",
                "title": "Verify the selected release",
                "platform": "OP-E05",
                "source": "https://example.org/issue",
                "requirements": ["X-1"],
                "tests": ["tests/test_example.py::test_lookup"],
                "evidence": ["fixture.json"],
                "observation": "The observed pin differs.",
                "reproduction": "Request the pinned concept.",
                "expected": "Echo the pin.",
                "impact": "The result cannot be reproduced.",
                "workaround": "Fail closed.",
                "acceptance": "The response names the requested pin.",
                "on_change": "Use the published continuation token.",
            }
        ],
    }


class PackageTests(unittest.TestCase):
    def test_published_matching_limit_followup_preserves_its_issue_and_complete_handling(self):
        # Given the real decision catalogue, when a team brief is generated, then
        # issue references and the handling after them remain visible to the team.
        brief = packages.generate()["cadsr.md"]
        section = brief.split("## cadsr-match-latency\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn(
            "**When this changes.** Replace the two provisional limits with separately "
            "measured total-input limits through #797 and its specification decision; "
            "retain validation before upstream work. Faster responses alone do not justify "
            "an arbitrary increase, and vmMatch measurements will not set the CDE Match limit.",
            section.splitlines(),
        )

    def test_an_exact_live_failure_is_qualified_but_another_failure_is_not(self):
        source, fixture, live = catalogue(), report("fixture"), report("live")
        first, second = live["tests"]
        live["tests"][first]["outcome"] = "failed"
        source["live_failures"][first] = "lookup-pin"
        excused = packages.qualifications(source, fixture, live)
        text = packages.overview(source, fixture, live, excused)
        self.assertIn("| `lookup` | PASS (fixture only) | lookup-pin |", text)
        # From docs/ a bare tests/ path would read as the unit suite; the suite is acceptance/.
        self.assertIn(f"`acceptance/{first}` → `lookup-pin`", text)
        live["tests"][second]["outcome"] = "failed"
        text = packages.overview(source, fixture, live, excused)
        self.assertIn("| `lookup` | FAIL |", text)
        self.assertIn("0 formal PASS (fixture only)", text)

    def test_stale_unrun_unrelated_or_fixture_failure_cannot_be_a_live_exception(self):
        for change, message in (
            ("unknown-test", "Unknown exact"),
            ("unknown-entry", "Unknown exact"),
            ("unrun", "observed failure"),
            ("fixture-failure", "fixture failure"),
            ("unrelated", "affected tests"),
        ):
            with self.subTest(change=change):
                source, fixture, live = catalogue(), report("fixture"), report("live")
                first = next(iter(live["tests"]))
                live["tests"][first]["outcome"] = "failed"
                source["live_failures"][first] = "lookup-pin"
                self.alter_qualification(change, source, fixture, live, first)
                with self.assertRaisesRegex(ValueError, message):
                    packages.qualifications(source, fixture, live)

    @staticmethod
    def alter_qualification(change, source, fixture, live, first):
        if change == "unknown-test":
            source["live_failures"] = {"missing": "lookup-pin"}
        elif change == "unknown-entry":
            source["live_failures"][first] = "missing"
        elif change == "unrun":
            live["tests"][first]["outcome"] = "not_live"
        elif change == "fixture-failure":
            fixture["tests"][first]["outcome"] = "failed"
        else:
            source["entries"][0]["tests"] = ["unrelated"]

    def test_incompatible_report_pairs_are_rejected(self):
        variants = [
            {"mode": "fixture"},
            {"suite": {"digest": "different"}},
            {"tests": {}},
            {"tools": {}},
        ]
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                packages.validate_reports(report("fixture"), report("live") | variant)

    def test_invalid_catalogue_references_and_fields_fail_before_rendering(self):
        fixture = json.loads(
            (packages.ROOT / packages.EVIDENCE / "acceptance-fixture.json").read_text()
        )
        source = yaml.safe_load((packages.ROOT / packages.DIRECTORY / "catalogue.yaml").read_text())
        for changes in (
            {"requirements": ["unknown"]},
            {"tests": ["unknown"]},
            {"evidence": ["missing"]},
            {"evidence": []},
            {"tests": "not-a-list"},
            {"team": "unknown"},
            {"impact": ""},
            {"on_change": ""},
            {"on_change": "   "},
            {"on_change": None},
            {"on_change": 42},
            {"extra": "not supported"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                packages.validate_entry(source["entries"][0] | changes, fixture, packages.ROOT)

    def test_evidence_links_preserve_kind_date_hash_and_request_but_not_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record = {
                "kind": "recorded",
                "recorded_on": "2026-10-03",
                "request": {
                    "method": "GET",
                    "surface": "evs",
                    "path": "/concept/pinned",
                    "headers": {"Authorization": "fixture-only-marker"},
                },
            }
            (root / "fixture.json").write_text(json.dumps(record))
            text = packages.evidence_line(root, "fixture.json")
            self.assertIn("recorded on 2026-10-03; GET evs /concept/pinned", text)
            self.assertIn("../../fixture.json", text)
            self.assertNotIn("fixture-only-marker", text)
            (root / "fixture.json").write_text(json.dumps(record | {"kind": "crafted"}))
            changed = packages.evidence_line(root, "fixture.json")
            self.assertIn("— crafted;", changed)
            self.assertNotEqual(text.split("SHA-256")[1], changed.split("SHA-256")[1])

    def test_entry_renders_repo_root_test_paths_and_optional_handling(self):
        source, fixture, live = catalogue(), report("fixture"), report("live")
        entry = source["entries"][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence = root / "fixture.json"
            evidence.write_text('{"kind":"crafted"}')
            crafted = packages.entry_text(entry, fixture, live, root)
            evidence.write_text("{}")
            with_handling = packages.entry_text(entry, fixture, live, root)
            del entry["on_change"]
            without_handling = packages.entry_text(entry, fixture, live, root)

        text = "\n".join(crafted)
        for field in (
            "observation",
            "reproduction",
            "expected",
            "impact",
            "workaround",
            "acceptance",
        ):
            self.assertIn(entry[field], text)
        self.assertIn("**OP-E05**", text)
        self.assertIn("`X-1`", text)
        row = "| `acceptance/tests/test_example.py::test_lookup` | 2 passed | 2 not_live |"
        self.assertIn(row, crafted)
        self.assertIn(row, with_handling)
        heading = "**When this changes"
        self.assertEqual(
            [line for line in with_handling if line.startswith(heading)],
            ["**When this changes.** Use the published continuation token."],
        )
        self.assertEqual([line for line in without_handling if line.startswith(heading)], [])

    def test_duplicate_ids_are_rejected_and_check_detects_changed_generated_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_inputs(root)
            with patch.object(packages, "ROOT", root), patch("sys.argv", ["generate"]):
                packages.main()
            with patch.object(packages, "ROOT", root), patch("sys.argv", ["generate", "--check"]):
                packages.main()
                for name in ("evs.md", "ssis-dependencies.md"):
                    with self.subTest(stale=name):
                        path = root / packages.DIRECTORY / name
                        current = path.read_text()
                        path.write_text("stale")
                        with self.assertRaises(SystemExit) as raised:
                            packages.main()
                        self.assertEqual(str(raised.exception), f"Regenerate docs/upstream/{name}")
                        path.write_text(current)
            source = catalogue()
            source["entries"].append(copy.deepcopy(source["entries"][0]))
            (root / packages.DIRECTORY / "catalogue.yaml").write_text(yaml.safe_dump(source))
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                packages.generate(root)

    def test_shared_si_dependency_output_preserves_independent_register_fixture(self):
        register = {
            "owner": "Risk steward",
            "transport": {"method": "POST"},
            "coverage": "all fixture families",
            "fallback": "upstream_unavailable",
            "queries": [
                {
                    "id": "fixture-family",
                    "operation": "fixture_operation",
                    "consumers": ["first_tool", "second_tool"],
                    "requirements": ["X-1", "X-2"],
                    "evidence": "crafted/fixture.json",
                }
            ],
        }
        paragraphs = (
            "# Shared SI query dependencies",
            (
                "Generated from [ssis-queries.yaml](ssis-queries.yaml) by "
                "`pdm run python scripts/upstream_requirements.py`; never edit the table by hand."
            ),
            (
                "The [team response relayed on 8 October 2026](team-responses-2026-10-08.md) "
                "states maintenance mode and no funding for new API development or maintenance. "
                "This is an attributed dated report, not an independently verified current status."
            ),
            (
                "Risk-record owner: **Risk steward**. EVS SPARQL and caDSR APIs are published "
                "candidate alternatives, not implemented or equivalent fallbacks. "
                "A missing upstream capability stays visible."
            ),
            (
                "Transport: `{'method': 'POST'}`. Coverage: all fixture families. "
                "Caller error fallback: `upstream_unavailable`."
            ),
            (
                "| Query family | Client operation | Consumers | Requirements | Evidence |\n"
                "|---|---|---|---|---|\n"
                "| `fixture-family` | `fixture_operation` | first_tool, second_tool | X-1, X-2 | "
                "[crafted/fixture.json](../../acceptance/fixtures/crafted/fixture.json) |"
            ),
            (
                "The bounded identity request is crafted from "
                "recorded evidence, not a new live recording. "
                "Element projections retain historical "
                "role/status rows with synthetic one-distinct-label assumptions; the historical "
                "MIN labels do not establish uniqueness. Element and value public-ID projections "
                "are crafted in memory, not complete current answers. "
                "Closure counters are crafted policy-boundary responses, not measured historical "
                "graph sizes. "
                "Identifier and remaining-budget "
                "LIMIT instances are parameters of these families. Historical REST façade, "
                "unbounded identity and values-by-public-id forms in the "
                "[request history](../../acceptance/request-forms/ssis.md) are inactive."
            ),
        )
        expected = "\n\n".join(paragraphs)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / packages.DIRECTORY).mkdir(parents=True)
            (root / packages.DIRECTORY / "ssis-queries.yaml").write_text(yaml.safe_dump(register))
            self.assertEqual(packages.ssis_dependencies(root), f"{expected}\n")

    def test_shared_si_register_maps_content_hops_to_their_spec_requirements(self):
        entries = yaml.safe_load(SSIS_REGISTER.read_text())["queries"]
        self.assertEqual(
            {entry["id"]: entry["requirements"] for entry in entries},
            {
                "graph-identities": ["X-1", "X-2", "X-3", "get_release_alignment-1"],
                "elements-exact": ["find_data_elements_for_concept-1", "ground_value-2"],
                "elements-descendants": ["find_data_elements_for_concept-1"],
                "values-exact": ["find_data_elements_for_concept-2", "ground_value-2"],
                "values-descendants": ["find_data_elements_for_concept-2"],
                "descendant-closure": ["find_data_elements_for_concept-6"],
            },
        )

    def test_shared_si_register_references_real_spec_requirements_and_tools(self):
        requirements = yaml.safe_load((packages.ROOT / "spec/requirements.yaml").read_text())
        tools = {spec.name for spec in SPECS}
        for entry in yaml.safe_load(SSIS_REGISTER.read_text())["queries"]:
            with self.subTest(family=entry["id"]):
                self.assertLessEqual(set(entry["requirements"]), requirements.keys())
                self.assertLessEqual(set(entry["consumers"]), tools)

    def test_shared_si_register_covers_each_client_operation_and_expansion_variant(self):
        operations = {
            name: method
            for name, method in inspect.getmembers(SSISClient, inspect.isfunction)
            if not name.startswith("_")
        }
        variants = {}
        for entry in yaml.safe_load(SSIS_REGISTER.read_text())["queries"]:
            variants.setdefault(entry["operation"], []).append(
                entry["kwargs"].get("expand_descendants")
            )
        self.assertEqual(variants.keys(), operations.keys())
        for operation, method in operations.items():
            parameters = inspect.signature(method).parameters
            expected = [False, True] if "expand_descendants" in parameters else [None]
            self.assertEqual(variants[operation], expected, operation)

    @staticmethod
    def write_inputs(root):
        for path in (packages.DIRECTORY, packages.EVIDENCE, Path("spec")):
            (root / path).mkdir(parents=True)
        (root / "spec/requirements.yaml").write_text("X-1: {}\n")
        (root / "fixture.json").write_text('{"kind":"crafted"}')
        (root / packages.DIRECTORY / "catalogue.yaml").write_text(yaml.safe_dump(catalogue()))
        (root / packages.DIRECTORY / "ssis-queries.yaml").write_text(SSIS_REGISTER.read_text())
        for mode in ("fixture", "live"):
            (root / packages.EVIDENCE / f"acceptance-{mode}.json").write_text(
                json.dumps(report(mode))
            )
