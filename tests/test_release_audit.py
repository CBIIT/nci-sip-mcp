"""The common release guard trusts the latest exact-main Python audit, not npm's job."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
AUDIT_ROUTE = (
    "repos/CBIIT/nci-sip-mcp/actions/workflows/audit.yml/runs"
    f"?head_sha={SHA}&branch=main&per_page=100"
)
JOBS_ROUTE = "repos/CBIIT/nci-sip-mcp/actions/runs/10/attempts/2/jobs?per_page=100"
DEFAULT = object()
CLEAN_STEP = {
    "name": "Record clean Python audit for Release",
    "status": "completed",
    "conclusion": "success",
}


def audit_run(**changes):
    return {
        "id": 10,
        "run_attempt": 2,
        "head_sha": SHA,
        "head_branch": "main",
        "event": "push",
        "path": ".github/workflows/audit.yml",
        "status": "completed",
        "conclusion": "failure",
    } | changes


def audit_job(**changes):
    return {
        "id": 20,
        "run_id": 10,
        "name": "pip-audit",
        "status": "completed",
        "conclusion": "success",
        "steps": [CLEAN_STEP],
    } | changes


def pages(key, rows):
    return [{"total_count": len(rows), key: rows}]


def guard(runs=DEFAULT, jobs=DEFAULT, status=0):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        command = root / "gh"
        command.write_text(
            f"#!{sys.executable}\nimport json,os,sys\nfrom pathlib import Path\n"
            "with Path(os.environ['CALLS']).open('a') as stream:\n"
            "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "responses=json.loads(os.environ['RESPONSES'])\n"
            "print(json.dumps(responses.get(sys.argv[-1], {'workflow_runs': [{"
            f"'id': 1, 'head_sha': '{SHA}', 'head_branch': 'main', 'event': 'push', "
            "'path': '.github/workflows/ci.yml', 'conclusion': 'success'}]})))\n"
            "sys.exit(int(os.environ['API_STATUS']))\n"
        )
        command.chmod(0o755)
        responses = {
            AUDIT_ROUTE: pages("workflow_runs", [audit_run()]) if runs is DEFAULT else runs,
            JOBS_ROUTE: pages("jobs", [audit_job()]) if jobs is DEFAULT else jobs,
            "repos/CBIIT/nci-sip-mcp/actions/runs/10/attempts/1/jobs?per_page=100": pages(
                "jobs", [audit_job()]
            ),
            "repos/CBIIT/nci-sip-mcp/actions/runs/1/attempts/1/jobs?per_page=100": pages(
                "jobs", [audit_job(run_id=1)]
            ),
        }
        calls = root / "calls"
        result = subprocess.run(  # noqa: S603 - real guard, fixed local API executable and responses
            [sys.executable, "-m", "scripts.release_ci", SHA, "--audit"],
            cwd=ROOT,
            env=os.environ
            | {
                "PATH": directory + os.pathsep + os.environ["PATH"],
                "GITHUB_REPOSITORY": "CBIIT/nci-sip-mcp",
                "RESPONSES": json.dumps(responses),
                "API_STATUS": str(status),
                "CALLS": str(calls),
            },
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result, [json.loads(line) for line in calls.read_text().splitlines()]


class ReleaseAuditGuardTest(unittest.TestCase):
    def test_invalid_response_shapes_are_not_misreported_as_missing_audits(self):
        reports = (
            ([], "Audit response must contain its pages"),
            ({"workflow_runs": []}, "Audit response must contain its pages"),
            ([None], "Audit page must be an object"),
            (
                [{"total_count": True, "workflow_runs": [audit_run()]}],
                "Audit page has no complete inventory",
            ),
            (
                [{"total_count": 1, "workflow_runs": {"run": audit_run()}}],
                "Audit page has no complete inventory",
            ),
        )
        for runs, reason in reports:
            with self.subTest(runs=runs):
                result, _ = guard(runs=runs)
                self.assertEqual(result.returncode, 1)
                self.assertIn(reason, result.stderr)
                self.assertIn("gh workflow run release.yml", result.stderr)

    def test_malformed_job_names_are_not_misreported_as_a_missing_python_job(self):
        for name in ("", 1):
            with self.subTest(name=name):
                result, _ = guard(jobs=pages("jobs", [audit_job(name=name)]))
                self.assertEqual(result.returncode, 1)
                self.assertIn("Audit job has no name", result.stderr)
                self.assertIn("gh workflow run release.yml", result.stderr)

    def test_empty_inventories_name_the_missing_evidence_not_a_malformed_page(self):
        result, _ = guard(runs=pages("workflow_runs", []))
        self.assertEqual(result.returncode, 1)
        self.assertIn("No Audit run for the main commit", result.stderr)
        result, _ = guard(jobs=pages("jobs", []))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Audit has no unique Python audit job", result.stderr)

    def test_malformed_job_identity_and_page_shapes_refuse_with_a_controlled_next_step(self):
        reports = (
            [None],
            [{"total_count": True, "jobs": [audit_job()]}],
            [{"total_count": -1, "jobs": []}],
            [{"total_count": 1, "jobs": {"job": audit_job()}}],
            pages("jobs", [None]),
            pages("jobs", [audit_job(id=0)]),
            pages("jobs", [audit_job(id=True)]),
            pages("jobs", [audit_job(id="20")]),
            pages("jobs", [audit_job(name=1)]),
            pages("jobs", [audit_job(name="")]),
        )
        for jobs in reports:
            with self.subTest(jobs=jobs):
                result, _ = guard(jobs=jobs)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("gh workflow run release.yml", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_malformed_run_rows_and_repeated_run_ids_cannot_authorize_release(self):
        reports = (
            pages("workflow_runs", [None]),
            pages("workflow_runs", [audit_run(id=0)]),
            pages("workflow_runs", [audit_run(id=True)]),
            pages("workflow_runs", [audit_run(run_attempt=0)]),
            pages("workflow_runs", [audit_run(run_attempt="2")]),
            pages("workflow_runs", [audit_run(run_attempt=1), audit_run()]),
        )
        for runs in reports:
            with self.subTest(runs=runs):
                result, _ = guard(runs=runs)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("gh workflow run release.yml", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_duplicate_job_identities_with_different_names_cannot_authorize_release(self):
        result, _ = guard(jobs=pages("jobs", [audit_job(), audit_job(name="npm audit")]))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("gh workflow run release.yml", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_newest_schedule_and_manual_audits_protect_the_same_main_commit(self):
        for event in ("schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                result, calls = guard(runs=pages("workflow_runs", [audit_run(event=event)]))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls[0], ["api", "--paginate", "--slurp", AUDIT_ROUTE])

    def test_run_pagination_cannot_hide_a_newer_failure(self):
        runs = [
            {"total_count": 2, "workflow_runs": [audit_run(id=1, run_attempt=1)]},
            {"total_count": 2, "workflow_runs": [audit_run()]},
        ]
        result, _ = guard(runs=runs, jobs=pages("jobs", [audit_job(conclusion="failure")]))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("gh workflow run release.yml", result.stderr)

    def test_successful_python_job_allows_release_even_when_npm_fails_the_workflow(self):
        result, calls = guard()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [
                ["api", "--paginate", "--slurp", AUDIT_ROUTE],
                ["api", "--paginate", "--slurp", JOBS_ROUTE],
            ],
        )

    def test_successful_python_job_without_clean_evidence_refuses_release(self):
        for steps in (
            [],
            None,
            [None],
            [CLEAN_STEP | {"conclusion": "skipped"}],
            [CLEAN_STEP | {"status": "in_progress"}],
            [CLEAN_STEP, CLEAN_STEP],
        ):
            with self.subTest(steps=steps):
                result, _ = guard(jobs=pages("jobs", [audit_job(steps=steps)]))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("Python audit has no successful clean verdict", result.stderr)

    def test_unfinished_or_unsuccessful_python_job_refuses_with_the_next_step(self):
        rows = (
            [],
            [audit_job(conclusion="failure")],
            [audit_job(conclusion="skipped")],
            [audit_job(conclusion="cancelled")],
            [audit_job(status="in_progress", conclusion=None)],
            [audit_job(status="in_progress")],
            [audit_job(name="renamed-audit")],
            [audit_job(run_id=99)],
            [audit_job(), audit_job(id=21)],
        )
        for jobs in rows:
            with self.subTest(jobs=jobs):
                result, _ = guard(jobs=pages("jobs", jobs))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("Audit", result.stderr)
                self.assertIn("gh workflow run release.yml", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_missing_wrong_or_incomplete_run_evidence_never_authorizes_release(self):
        values = (
            pages("workflow_runs", []),
            [],
            None,
            {},
            pages("workflow_runs", [audit_run(head_sha="b" * 40)]),
            pages("workflow_runs", [audit_run(head_branch="issue/715")]),
            pages("workflow_runs", [audit_run(event="pull_request")]),
            pages("workflow_runs", [audit_run(path=".github/workflows/ci.yml")]),
            pages("workflow_runs", [audit_run(run_attempt=True)]),
            [{"total_count": 2, "workflow_runs": [audit_run()]}],
        )
        for runs in values:
            with self.subTest(runs=runs):
                result, _ = guard(runs=runs)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("gh workflow run release.yml", result.stderr)

    def test_newest_run_latest_attempt_is_used_even_when_an_older_run_passed(self):
        for runs in (
            [audit_run(id=1, run_attempt=1), audit_run()],
            [audit_run(), audit_run(id=1, run_attempt=1)],
        ):
            with self.subTest(runs=runs):
                result, calls = guard(
                    runs=pages("workflow_runs", runs),
                    jobs=pages("jobs", [audit_job(conclusion="failure")]),
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(calls[-1], ["api", "--paginate", "--slurp", JOBS_ROUTE])

    def test_api_error_cannot_authorize_release_or_leak_the_response(self):
        result, _ = guard(status=23)
        self.assertEqual(result.returncode, 1)
        self.assertIn("gh workflow run release.yml", result.stderr)
        self.assertNotIn("workflow_runs", result.stderr)
