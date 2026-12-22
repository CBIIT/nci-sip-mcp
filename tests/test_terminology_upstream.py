"""The upstream audit accepts only a reachable pin with exact successful CI evidence."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nci_sip_mcp import terminology_pin

ROOT = Path(__file__).resolve().parents[1]
COMMIT = terminology_pin.read_commit()
RUN_URL = f"{terminology_pin.REPOSITORY}/actions/runs/123"
RUN = {
    "head_sha": COMMIT,
    "head_branch": "main",
    "event": "push",
    "status": "completed",
    "conclusion": "success",
    "html_url": RUN_URL,
}
GH = f"""#!/bin/sh
case "$1:$2:$#" in
  'api:repos/hniedner/terminology-semantic-index/compare/{COMMIT}...main:2')
    if [ "$COMPARE" = unavailable ]; then exit 23; fi
    printf '%s' "$COMPARE" ;;
  'api:repos/hniedner/terminology-semantic-index/actions/workflows/ci.yml/runs?head_sha={COMMIT}&branch=main&event=push&per_page=1:2')
    printf '%s' "$RUNS" ;;
  *) exit 64 ;;
esac
"""


class TerminologyUpstreamTest(unittest.TestCase):
    def audit(self, *, compare='{"status":"ahead"}', runs=None, available=True):
        with TemporaryDirectory() as directory:
            if available:
                gh = Path(directory) / "gh"
                gh.write_text(GH)
                gh.chmod(0o700)
            return subprocess.run(
                [sys.executable, "-m", "scripts.terminology_audit", "verify-upstream"],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": directory,
                    "COMPARE": compare,
                    "RUNS": json.dumps({"workflow_runs": [RUN]} if runs is None else runs),
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )

    def assert_refused(self, result, diagnostic):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(diagnostic, result.stderr)

    def test_exact_successful_main_ci_is_reported_for_a_reachable_pin(self):
        for comparison in ("identical", "ahead"):
            with self.subTest(comparison=comparison):
                result = self.audit(compare=json.dumps({"status": comparison}))
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(
                    result.stdout.strip(), f"Reviewed terminology index {COMMIT}: {RUN_URL}"
                )

    def test_refuses_unavailable_or_malformed_github_evidence(self):
        self.assert_refused(self.audit(available=False), "GitHub CLI is required")
        for compare, diagnostic in (
            ("unavailable", "returned non-zero exit status 23"),
            ("{", "JSONDecodeError"),
            ("[]", "Expected a GitHub API object"),
            ('{"status":"diverged"}', "not reachable from upstream main"),
        ):
            with self.subTest(compare=compare):
                self.assert_refused(self.audit(compare=compare), diagnostic)

    def test_refuses_missing_or_wrong_main_ci_evidence(self):
        for bad in ({}, {"workflow_runs": {}}, {"workflow_runs": []}, {"workflow_runs": [None]}):
            with self.subTest(runs=bad):
                self.assert_refused(self.audit(runs=bad), "has no successful main CI run")
        for field, wrong in (
            ("head_sha", "f" * 40),
            ("head_branch", "topic"),
            ("event", "pull_request"),
            ("status", "in_progress"),
            ("conclusion", "failure"),
        ):
            with self.subTest(field=field):
                result = self.audit(runs={"workflow_runs": [RUN | {field: wrong}]})
                self.assert_refused(result, "has no successful main CI run")
