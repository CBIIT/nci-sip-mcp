"""Verified audit findings can warn; missing, malformed or failed evidence cannot."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from advisory_contract import npm_report

ROOT = Path(__file__).resolve().parents[1]


def pip_report(vulnerable=False):
    return {
        "dependencies": [
            {
                "name": "fixture",
                "version": "1.0",
                "vulns": [{"id": "CVE-2099-1"}] if vulnerable else [],
            }
        ],
        "fixes": [],
    }


def text_if_present(path):
    return path.read_text() if path.exists() else ""


def run_gate(kind, content, exit_code=0, enforce=False, output=False, broken=None):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        report = root / "report.json"
        summary = root / "summary"
        written = root / "output"
        if content is not None:
            report.write_text(content if isinstance(content, str) else json.dumps(content))
        blocked = root / "blocked"
        blocked.mkdir()
        environment = os.environ | {
            "GITHUB_STEP_SUMMARY": str(blocked if broken == "summary" else summary),
            "GITHUB_OUTPUT": {"output": str(blocked)}.get(broken, str(written)),
        }
        if broken == "missing-output":
            environment.pop("GITHUB_OUTPUT", None)
        argv = [
            sys.executable,
            "-m",
            "scripts.advisory_gate",
            kind,
            str(report),
            "--exit-code",
            str(exit_code),
            "--enforce",
            str(enforce).lower(),
        ]
        if output:
            argv.append("--output-advisories")
        result = subprocess.run(  # noqa: S603 - real gate and fixed local report files
            argv,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result, text_if_present(summary), text_if_present(written)


class AdvisoryGateTest(unittest.TestCase):
    def test_missing_producer_exit_code_is_a_usage_error_not_an_audit_verdict(self):
        with TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            report.write_text(json.dumps(pip_report()))
            result = subprocess.run(  # noqa: S603 - real CLI with a deliberately missing argument
                [sys.executable, "-m", "scripts.advisory_gate", "pip", str(report)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("required: --exit-code", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_default_reporting_does_not_publish_unrequested_step_outputs(self):
        result, summary, output = run_gate("pip", pip_report())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0 finding(s)", summary)
        self.assertEqual(output, "")

    def test_partial_python_records_cannot_be_promoted_to_verified_findings(self):
        clean = pip_report()
        dependency = clean["dependencies"][0]
        rows = (
            (clean | {"error": {}}, 0),
            (clean | {"fixes": {}}, 0),
            ({"dependencies": [dependency | {"skip_reason": "unavailable"}], "fixes": []}, 0),
            ({"dependencies": [dependency | {"error": {}}], "fixes": []}, 0),
            ({"dependencies": [dependency | {"name": ""}], "fixes": []}, 0),
            ({"dependencies": [dependency | {"version": ""}], "fixes": []}, 0),
            ({"dependencies": [dependency | {"vulns": {}}], "fixes": []}, 0),
            ({"dependencies": [dependency | {"vulns": [{}]}], "fixes": []}, 1),
            ({"dependencies": [dependency | {"vulns": [{"id": ""}]}], "fixes": []}, 1),
        )
        for report, exit_code in rows:
            with self.subTest(report=report):
                result, _, output = run_gate("pip", report, exit_code, output=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("evidence", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(output, "")

    def test_validated_findings_enforce_or_warn_without_changing_the_publication_verdict(self):
        for kind, report in (("pip", pip_report(True)), ("npm", npm_report("high"))):
            for enforce, code, annotation in ((False, 0, "::warning::"), (True, 1, "::error::")):
                with self.subTest(kind=kind, enforce=enforce):
                    result, summary, output = run_gate(kind, report, 1, enforce, True)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertIn(annotation, result.stdout)
                    self.assertIn("publishing is blocked", summary)
                    self.assertEqual(output, "advisories=found\n")

    def test_clean_reports_and_npm_below_high_allow_the_existing_publication_verdict(self):
        for kind, report in (
            ("pip", pip_report()),
            ("npm", npm_report()),
            ("npm", npm_report("low")),
            ("npm", npm_report("moderate")),
        ):
            with self.subTest(kind=kind, report=report):
                result, summary, output = run_gate(kind, report, enforce=True, output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("0 finding(s)", summary)
                self.assertEqual(output, "advisories=none\n")
                self.assertNotIn("::warning::", result.stdout)

    def test_command_failure_or_inconsistent_exit_code_is_never_a_warning(self):
        for kind, report, exit_code in (
            ("pip", pip_report(), 1),
            ("pip", pip_report(True), 0),
            ("pip", pip_report(True), 23),
            ("npm", npm_report(), 1),
            ("npm", npm_report("high"), 0),
            ("npm", npm_report("high"), 23),
        ):
            with self.subTest(kind=kind, exit_code=exit_code):
                result, _, output = run_gate(kind, report, exit_code, output=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("evidence", result.stderr)
                self.assertNotIn("::warning::", result.stdout)
                self.assertEqual(output, "")

    def test_incomplete_or_malformed_pip_evidence_cannot_report_a_clean_audit(self):
        reports = (
            None,
            "not json",
            [],
            {},
            {"dependencies": [], "fixes": []},
            {"dependencies": [{"name": "fixture", "skip_reason": "unknown package"}], "fixes": []},
            {"dependencies": [{"name": "fixture", "version": 1, "vulns": []}], "fixes": []},
            {"dependencies": [{"name": "fixture", "version": "1", "vulns": [{}]}], "fixes": []},
        )
        for report in reports:
            with self.subTest(report=report):
                result, _, output = run_gate("pip", report, output=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("evidence", result.stderr)
                self.assertEqual(output, "")
                self.assertNotIn("Traceback", result.stderr)

    def test_npm_errors_inventories_and_counts_must_be_trustworthy(self):
        clean = npm_report()
        reports = (
            None,
            {},
            clean | {"error": {}},
            clean | {"auditReportVersion": 99},
            clean
            | {
                "metadata": {
                    "dependencies": {"total": 0},
                    "vulnerabilities": clean["metadata"]["vulnerabilities"],
                }
            },
            clean
            | {
                "metadata": {
                    "dependencies": {"total": True},
                    "vulnerabilities": clean["metadata"]["vulnerabilities"],
                }
            },
            clean | {"vulnerabilities": {"fixture": {"severity": "high"}}},
            clean | {"vulnerabilities": {"fixture": {"severity": "typo"}}},
            clean
            | {
                "metadata": {
                    "dependencies": {"total": 1},
                    "vulnerabilities": clean["metadata"]["vulnerabilities"] | {"total": 1},
                }
            },
        )
        for report in reports:
            with self.subTest(report=report):
                result, _, output = run_gate("npm", report, output=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("evidence", result.stderr)
                self.assertEqual(output, "")

    def test_output_or_summary_failure_cannot_claim_a_completed_audit(self):
        for broken in ("output", "summary", "missing-output"):
            with self.subTest(broken=broken):
                result, _, _ = run_gate("npm", npm_report(), output=True, broken=broken)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("evidence", result.stderr)
                self.assertNotIn("0 finding(s)", result.stdout)
