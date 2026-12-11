"""The aggregate trusts complete raw evidence for the committed scope, not a score."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.validation.mutation_coverage import identity
from scripts.validation.mutation_diff import git
from scripts.validation.mutmut_bridge import MUTMUT_VERSION
from scripts.validation.mutmut_verdict import evidence_path

ROOT = Path(__file__).resolve().parents[1]
FILE = "src/demo.py"
TARGET = "demo.x_target__mutmut_"
OLD = "demo.x_old__mutmut_1"
NODE = "repo/tests/test_demo.py::test_target"


class MutmutGateTest(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = scratch / "source"
        self.repo.mkdir()
        git(self.repo, "init", "--quiet", "--initial-branch=main")
        git(self.repo, "config", "user.name", "Test role")
        git(self.repo, "config", "user.email", "test@example.invalid")
        path = self.repo / FILE
        path.parent.mkdir()
        path.write_text("def target():\n    return 1\n\ndef old():\n    return 3\n")
        git(self.repo, "add", "--all")
        git(self.repo, "commit", "--quiet", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD").strip()
        path.write_text("def target():\n    return 2\n\ndef old():\n    return 3\n")
        git(self.repo, "commit", "--quiet", "-am", "head")
        self.tree = identity(self.repo)
        self.results = scratch / "results"

    def location(self, package, domain):
        return self.results / f"mutmut-leg-{package}-{domain}"

    def evidence(self, core_domains=("unit", "selftest", "fixture")):
        data = {
            "unit": {TARGET + "1": 1, TARGET + "2": 33, OLD: 1},
            "selftest": {TARGET + "1": 0, TARGET + "2": 5, OLD: 0},
            "fixture": {TARGET + "1": 33, TARGET + "2": 33, OLD: 36},
        }
        for package in ("core", "acceptance"):
            for domain, exits in data.items():
                path = self.location(package, domain)
                path.mkdir(parents=True)
                executed = package == "core" and domain in core_domains
                (path / "manifest.json").write_text(
                    json.dumps(
                        {
                            **self.tree,
                            "base": self.base,
                            "version": MUTMUT_VERSION,
                            "package": package,
                            "domain": domain,
                            "executed": executed,
                        }
                    )
                )
                if executed:
                    meta = path / "raw" / (FILE + ".meta")
                    meta.parent.mkdir(parents=True)
                    meta.write_text(json.dumps({"exit_code_by_key": exits}))
                    self.assertion_evidence(path, exits)

    def assertion_evidence(self, leg, exits):
        (leg / "clean-routes.json").write_text(
            json.dumps(
                {
                    "demo.x_target": [NODE],
                    "demo.x_old": [NODE],
                }
            )
        )
        (leg / "failures").mkdir(exist_ok=True)
        for key, code in exits.items():
            if code == 1:
                evidence_path(leg / "failures", key).write_text(
                    json.dumps(
                        {
                            "key": key,
                            "status": 1,
                            "completed": [NODE],
                            "failures": [
                                {
                                    "node": NODE,
                                    "phase": "call",
                                    "kind": "builtins.AssertionError",
                                    "category": "exception",
                                }
                            ],
                        }
                    )
                )

    def publish_shards(self):
        published = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for package in ("core", "acceptance"):
            for domain, count in {"unit": 2, "selftest": 1, "fixture": 6}.items():
                original = self.location(package, domain)
                slots = count if package == "core" else 1
                for index in range(1, slots + 1):
                    shard = published / f"mutmut-leg-{package}-{domain}-{index}"
                    self.publish_shard(original, shard, index, slots)
        return published

    def publish_shard(self, original, shard, index, slots):
        shutil.copytree(original, shard)
        manifest = shard / "manifest.json"
        fields = json.loads(manifest.read_text())
        manifest.write_text(json.dumps(fields | {"shard": index}))
        raw = shard / "raw" / (FILE + ".meta")
        if raw.is_file():
            owned = json.loads(raw.read_text())["exit_code_by_key"]
            exits = {
                key: code if offset % slots + 1 == index else None
                for offset, (key, code) in enumerate(owned.items())
            }
            raw.write_text(json.dumps({"exit_code_by_key": exits}))

    def gate(self, *, report_legs=False, results=None):
        published = self.publish_shards() if results is None else results
        self.published = published
        result = subprocess.run(  # noqa: S603 - fixed CLI and ephemeral test evidence
            [
                sys.executable,
                "-m",
                "scripts.validation.mutmut_gate",
                "--base",
                self.base,
                "--head",
                self.tree["sha"],
                "--results",
                str(published),
            ],
            cwd=self.repo,
            env=os.environ | {"PYTHONPATH": str(ROOT)},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.stderr, "")
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        if not report_legs:
            for row in rows:
                row.pop("leg_outcomes", None)
                row.pop("leg_counts", None)
        return result.returncode, rows

    def test_aggregate_requires_a_complete_disjoint_raw_key_union(self):
        self.evidence(core_domains=("unit", "selftest"))
        key = TARGET + "1"
        original = self.location("core", "unit") / "raw" / (FILE + ".meta")
        original.write_text(json.dumps({"exit_code_by_key": {key: 1, OLD: None}}))
        selftest = self.location("core", "selftest")
        (selftest / "raw" / (FILE + ".meta")).write_text(
            json.dumps(
                {
                    "exit_code_by_key": {key: 1, OLD: None},
                }
            )
        )
        self.assertion_evidence(selftest, {key: 1})
        published = self.publish_shards()
        self.assertEqual(self.gate(results=published)[1][0]["outcome"], "KILLED")

        first = published / "mutmut-leg-core-unit-1" / "raw" / (FILE + ".meta")
        second = published / "mutmut-leg-core-unit-2" / "raw" / (FILE + ".meta")
        second.write_text(json.dumps({"exit_code_by_key": {key: 1, OLD: None}}))
        status, rows = self.gate(results=published)
        self.assertEqual(status, 2)
        self.assertEqual(
            rows,
            [{"outcome": "INFRA", "message": f"Duplicate mutation verdict across shards: {key}"}],
        )

        for path in (first, second):
            path.write_text(json.dumps({"exit_code_by_key": {key: None, OLD: None}}))
        status, rows = self.gate(results=published)
        self.assertEqual(status, 2)
        self.assertEqual(
            rows,
            [{"outcome": "INFRA", "message": f"Missing mutation verdict across shards: {key}"}],
        )

    def test_a_baseline_backed_call_exception_wins_and_retains_other_leg_failures(self):
        self.evidence()
        key = TARGET + "1"
        unit = self.location("core", "unit")
        path = evidence_path(unit / "failures", key)
        report = json.loads(path.read_text())
        report["failures"][0]["kind"] = "builtins.TypeError"
        path.write_text(json.dumps(report))
        selftest = self.location("core", "selftest")
        (selftest / "raw" / (FILE + ".meta")).write_text(
            json.dumps(
                {
                    "exit_code_by_key": {key: 1, TARGET + "2": 5, OLD: None},
                }
            )
        )
        self.assertion_evidence(selftest, {key: 1})
        report["failures"][0].update(kind="builtins.ExceptionGroup", category="connection")
        evidence_path(selftest / "failures", key).write_text(json.dumps(report))
        for domain, exits in (
            ("unit", {key: 1, TARGET + "2": 33, OLD: None}),
            ("fixture", {key: -24, TARGET + "2": -24, OLD: None}),
        ):
            (self.location("core", domain) / "raw" / (FILE + ".meta")).write_text(
                json.dumps({"exit_code_by_key": exits})
            )
        status, rows = self.gate(report_legs=True)
        self.assertEqual(
            (status, rows),
            (
                1,
                [
                    {
                        "file": FILE,
                        "key": key,
                        "exits": {"unit": 1, "selftest": 1, "fixture": -24},
                        "leg_outcomes": {
                            "unit": "KILLED",
                            "selftest": "INFRA",
                            "fixture": "TIMEOUT",
                        },
                        "outcome": "KILLED",
                        "blocking": False,
                    },
                    {
                        "file": FILE,
                        "key": TARGET + "2",
                        "exits": {"unit": 33, "selftest": 5, "fixture": -24},
                        "leg_outcomes": {
                            "unit": "NO_TESTS",
                            "selftest": "NO_TESTS",
                            "fixture": "TIMEOUT",
                        },
                        "outcome": "TIMEOUT",
                        "blocking": True,
                    },
                    {
                        "outcome": "SUMMARY",
                        "counts": {"TIMEOUT": 1, "KILLED": 1},
                        "leg_counts": {
                            "core/unit": {"INFRA": 0, "TIMEOUT": 0},
                            "core/selftest": {"INFRA": 1, "TIMEOUT": 0},
                            "core/fixture": {"INFRA": 0, "TIMEOUT": 2},
                        },
                        "blocking": 1,
                    },
                ],
            ),
        )

    def test_fixture_exit_one_for_unrelated_connection_failure_cannot_be_credited(self):
        self.evidence(core_domains=("fixture",))
        leg = self.location("core", "fixture")
        (leg / "raw" / (FILE + ".meta")).write_text(
            json.dumps({"exit_code_by_key": {TARGET + "1": 1}})
        )
        key = TARGET + "1"
        self.assertion_evidence(leg, {key: 1})
        evidence = evidence_path(leg / "failures", key)
        report = json.loads(evidence.read_text())
        report["failures"][0].update(kind="builtins.ExceptionGroup", category="connection")
        evidence.write_text(json.dumps(report))
        expected = (
            1,
            [
                {
                    "file": FILE,
                    "key": key,
                    "exits": {"fixture": 1},
                    "outcome": "INFRA",
                    "blocking": True,
                },
                {"outcome": "SUMMARY", "counts": {"INFRA": 1}, "blocking": 1},
            ],
        )
        self.assertEqual(self.gate(), expected)
        evidence.unlink()
        self.assertEqual(self.gate(), expected)

    def test_only_untouched_unexecuted_catalogue_keys_are_omitted(self):
        self.evidence(core_domains=("selftest",))
        key = TARGET + "1"
        leg = self.location("core", "selftest")
        self.assertion_evidence(leg, {key: 1})
        meta = leg / "raw" / (FILE + ".meta")
        for raw, outcome in ((1, "KILLED"), (None, "INFRA")):
            with self.subTest(raw=raw):
                meta.write_text(json.dumps({"exit_code_by_key": {OLD: None, key: raw}}))
                blocking = raw is None
                self.assertEqual(
                    self.gate(),
                    (
                        int(blocking),
                        [
                            {
                                "file": FILE,
                                "key": key,
                                "exits": {"selftest": raw},
                                "outcome": outcome,
                                "blocking": blocking,
                            },
                            {
                                "outcome": "SUMMARY",
                                "counts": {outcome: 1},
                                "blocking": int(blocking),
                            },
                        ],
                    ),
                )

    def test_timeout_receipts_win_in_any_phase_and_other_noncall_failures_do_not_kill(self):
        self.evidence(core_domains=("fixture",))
        leg = self.location("core", "fixture")
        key = TARGET + "1"
        meta = leg / "raw" / (FILE + ".meta")
        destination = evidence_path(leg / "failures", key)
        for phase, raw in (("call", 1), ("setup", 1), ("teardown", 1), ("collection", 2)):
            for category in ("timeout", "exception"):
                with self.subTest(phase=phase, category=category):
                    meta.write_text(json.dumps({"exit_code_by_key": {key: raw}}))
                    destination.write_text(
                        json.dumps(
                            {
                                "key": key,
                                "status": raw,
                                "completed": [NODE],
                                "failures": [
                                    {
                                        "node": NODE,
                                        "phase": phase,
                                        "kind": "fixture",
                                        "category": category,
                                    }
                                ],
                            }
                        )
                    )
                    expected = "TIMEOUT" if category == "timeout" else "INFRA"
                    if phase == "call" and category == "exception":
                        expected = "KILLED"
                    status, rows = self.gate()
                    self.assertEqual(
                        (status, rows[0]["outcome"]), (int(expected != "KILLED"), expected)
                    )

    def test_assertion_from_a_node_not_routed_to_the_mutant_is_infrastructure(self):
        self.evidence()
        leg = self.location("core", "unit")
        (leg / "clean-routes.json").write_text(
            json.dumps({"demo.x_target": [], "demo.x_old": [NODE]})
        )
        status, rows = self.gate()
        self.assertEqual(status, 1)
        self.assertEqual(
            rows[1],
            {
                "file": FILE,
                "key": TARGET + "1",
                "exits": {"unit": 1, "selftest": 0, "fixture": 33},
                "outcome": "INFRA",
                "blocking": True,
            },
        )

    def test_ambiguous_raw_and_timeout_exits_do_not_count_as_a_kill(self):
        self.evidence(core_domains=("selftest",))
        leg = self.location("core", "selftest")
        meta = leg / "raw" / (FILE + ".meta")
        key = TARGET + "1"
        for raw, outcome in (
            (3, "INFRA"),
            (None, "INFRA"),
            (-24, "TIMEOUT"),
            (24, "TIMEOUT"),
            (36, "TIMEOUT"),
            (152, "TIMEOUT"),
            (255, "TIMEOUT"),
        ):
            with self.subTest(raw=raw):
                meta.write_text(json.dumps({"exit_code_by_key": {key: raw}}))
                self.assertEqual(
                    self.gate(),
                    (
                        1,
                        [
                            {
                                "file": FILE,
                                "key": key,
                                "exits": {"selftest": raw},
                                "outcome": outcome,
                                "blocking": True,
                            },
                            {"outcome": "SUMMARY", "counts": {outcome: 1}, "blocking": 1},
                        ],
                    ),
                )
        meta.write_text(json.dumps({"exit_code_by_key": {OLD: True}}))
        self.assertEqual(
            self.gate(),
            (
                2,
                [
                    {"outcome": "INFRA", "message": f"Invalid raw exit code for {OLD}"},
                ],
            ),
        )

    def test_survivors_only_block_in_touched_functions(self):
        self.evidence(core_domains=("unit",))
        (self.location("core", "unit") / "raw" / (FILE + ".meta")).write_text(
            json.dumps({"exit_code_by_key": {OLD: 0, TARGET + "1": 0}})
        )
        self.assertEqual(
            self.gate(),
            (
                1,
                [
                    {
                        "file": FILE,
                        "key": OLD,
                        "exits": {"unit": 0},
                        "outcome": "SURVIVED",
                        "blocking": False,
                    },
                    {
                        "file": FILE,
                        "key": TARGET + "1",
                        "exits": {"unit": 0},
                        "outcome": "SURVIVED",
                        "blocking": True,
                    },
                    {"outcome": "SUMMARY", "counts": {"SURVIVED": 2}, "blocking": 1},
                ],
            ),
        )

    def test_missing_domain_metadata_cannot_pass_even_when_the_other_domains_have_results(self):
        self.evidence()
        leg = self.location("core", "fixture")
        (leg / "raw" / (FILE + ".meta")).unlink()
        status, rows = self.gate()
        missing = self.published / "mutmut-leg-core-fixture-1"
        self.assertEqual(status, 2)
        self.assertEqual(
            rows,
            [
                {
                    "outcome": "INFRA",
                    "message": f"Missing or extra mutation source metadata: {missing}",
                }
            ],
        )

    def test_mismatched_mutant_inventory_cannot_be_renamed_to_an_observed_kill(self):
        self.evidence()
        meta = self.location("core", "fixture") / "raw" / (FILE + ".meta")
        meta.write_text(
            json.dumps({"exit_code_by_key": {f"{TARGET}9": 1, f"{TARGET}2": 33, OLD: 36}})
        )
        self.assertEqual(
            self.gate(),
            (
                2,
                [
                    {
                        "outcome": "INFRA",
                        "message": f"Mutant catalogue differs across domains for {FILE}",
                    }
                ],
            ),
        )

    def test_touched_function_without_a_route_in_any_domain_is_untested(self):
        self.evidence(core_domains=())
        status, rows = self.gate()
        self.assertEqual(
            (status, rows),
            (
                1,
                [
                    {
                        "file": FILE,
                        "key": "demo.x_target",
                        "exits": {},
                        "outcome": "NO_TESTS",
                        "blocking": True,
                    },
                    {"outcome": "SUMMARY", "counts": {"NO_TESTS": 1}, "blocking": 1},
                ],
            ),
        )
