"""The required ready-PR check waits for a current, usable Copilot review."""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from fakes import workflow_yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
JOB_NAME = "Automatic review finished"
REVIEWER = "copilot-pull-request-reviewer"
HEAD = "current-head-sha"


def review(commit_id, body="Looks good", login=REVIEWER):
    return {
        "user": {"login": login},
        "commit_id": commit_id,
        "body": body,
        "state": "COMMENTED",
    }


def workflow_and_job(test):
    matches = []
    paths = sorted((*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")))
    for path in paths:
        document = workflow_yaml(path.read_text(encoding="utf-8"))
        for job in document.get("jobs", {}).values():
            if job.get("name") == JOB_NAME:
                matches.append((path, document, job))
    test.assertEqual(
        len(matches),
        1,
        f"Exactly one workflow must define the required {JOB_NAME!r} job check",
    )
    return matches[0]


def run_step(test, job):
    scripts = [
        step["run"]
        for step in job.get("steps", [])
        if "run" in step
        and re.search(r"\bgh\b", step["run"])
        and re.search(r"\bsleep\b", step["run"])
    ]
    test.assertEqual(
        len(scripts),
        1,
        "The review poll must be an inline workflow run script using gh and sleep",
    )
    return scripts[0]


def run_workflow_script(script, *, draft=False, dependabot=False, responses=None, gh_fails=False):
    with tempfile.TemporaryDirectory() as temporary:
        temp = Path(temporary)
        binary = temp / "bin"
        binary.mkdir()
        gh_log = temp / "gh.jsonl"
        sleep_log = temp / "sleep.jsonl"
        counter = temp / "gh-count"
        event_path = temp / "event.json"
        output_path = temp / "output"
        event_path.write_text(
            json.dumps(
                {
                    "pull_request": {
                        "number": 42,
                        "draft": draft,
                        "head": {"sha": HEAD},
                        "user": {"login": "dependabot[bot]" if dependabot else "contributor"},
                    }
                }
            ),
            encoding="utf-8",
        )
        (binary / "gh").write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, pathlib, sys\n"
            "log = pathlib.Path(os.environ['GH_LOG'])\n"
            "counter = pathlib.Path(os.environ['GH_COUNT'])\n"
            "index = int(counter.read_text()) if counter.exists() else 0\n"
            "with log.open('a', encoding='utf-8') as stream:\n"
            "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "counter.write_text(str(index + 1))\n"
            "if os.environ.get('GH_FAIL') == '1':\n"
            "    print('simulated GitHub API read failure', file=sys.stderr)\n"
            "    raise SystemExit(1)\n"
            "responses = json.loads(os.environ['GH_RESPONSES'])\n"
            "print(json.dumps(responses[min(index, len(responses) - 1)]))\n",
            encoding="utf-8",
        )
        (binary / "sleep").write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "with open(os.environ['SLEEP_LOG'], 'a', encoding='utf-8') as stream:\n"
            "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n",
            encoding="utf-8",
        )
        (binary / "gh").chmod(0o755)
        (binary / "sleep").chmod(0o755)
        environment = os.environ.copy()
        environment.update(
            {
                "PATH": f"{binary}{os.pathsep}{environment['PATH']}",
                "GH_LOG": str(gh_log),
                "GH_COUNT": str(counter),
                "GH_RESPONSES": json.dumps(responses or [[]]),
                "GH_FAIL": "1" if gh_fails else "0",
                "SLEEP_LOG": str(sleep_log),
                "GITHUB_EVENT_PATH": str(event_path),
                "GITHUB_REPOSITORY": "example/project",
                "GITHUB_WORKSPACE": str(ROOT),
                "GITHUB_OUTPUT": str(output_path),
                "GITHUB_TOKEN": "fake-token",
                "GH_TOKEN": "fake-token",
            }
        )
        result = subprocess.run(  # noqa: S603 - fake gh and sleep isolate workflow execution
            ["/bin/bash", "-e", "-c", script],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return result, read_json_lines(gh_log), read_json_lines(sleep_log)


def read_json_lines(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def assert_action_sentence(test, output):
    actionable = re.compile(r"(?im)^.*\b(?:check|contact|request|rerun|retry)\b.*[.!?]$")
    test.assertRegex(output, actionable)


class AutomaticReviewWorkflowTest(unittest.TestCase):
    def test_required_check_is_read_only_ready_pr_only_and_cancels_older_pr_runs(self):
        _, workflow, job = workflow_and_job(self)
        triggers = workflow.get("on", workflow.get(True, {}))
        self.assertEqual(
            set(triggers["pull_request"]["types"]),
            {"opened", "reopened", "synchronize", "ready_for_review"},
        )
        self.assertNotIn("pull_request_target", triggers)
        self.assertEqual(workflow.get("permissions"), {"pull-requests": "read"})
        self.assertTrue(
            all(
                candidate.get("permissions", workflow["permissions"]) == {"pull-requests": "read"}
                for candidate in workflow["jobs"].values()
            )
        )
        concurrency = workflow["concurrency"]
        self.assertRegex(
            concurrency["group"],
            r"^[a-z0-9-]+-\$\{\{ github\.event\.pull_request\.number \}\}$",
        )
        self.assertIs(concurrency["cancel-in-progress"], True)
        self.assertIn(
            job.get("if"),
            {
                "!github.event.pull_request.draft",
                "github.event.pull_request.draft == false",
                "${{ !github.event.pull_request.draft }}",
                "${{ github.event.pull_request.draft == false }}",
            },
        )
        checkouts = [
            step.get("uses", "")
            for candidate in workflow["jobs"].values()
            for step in candidate.get("steps", [])
            if "checkout" in step.get("uses", "").lower()
        ]
        self.assertEqual(checkouts, [], "The review gate must not check out pull-request code")
        checkout_commands = re.compile(
            r"(?im)^\s*(?:git\s+(?:checkout|clone|fetch)|gh\s+pr\s+checkout)\b"
        )
        self.assertFalse(
            any(
                checkout_commands.search(step.get("run", ""))
                for candidate in workflow["jobs"].values()
                for step in candidate.get("steps", [])
            ),
            "The review gate must not fetch or check out pull-request code in a run step",
        )

    def test_only_a_non_refusal_review_on_the_live_head_completes_the_check(self):
        _, _, job = workflow_and_job(self)
        script = run_step(self, job)
        snapshots = [
            [review("previous-head-sha")],
            [review(HEAD, login="another-reviewer")],
            [review(HEAD, "Error: unable to complete this review")],
            [review(HEAD, "I cannot review this pull request")],
            [review(HEAD)],
        ]
        result, gh_calls, waits = run_workflow_script(script, responses=snapshots)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            len(gh_calls),
            5,
            "Stale, non-Copilot, and refusal reviews must not finish the check",
        )
        self.assertEqual(waits, [["60"], ["60"], ["60"], ["60"]])

    def test_ordinary_review_timeout_is_bounded_to_forty_minutes_and_reports_next_action(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(run_step(self, job), responses=[[]])
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        seconds = [int(wait[0]) for wait in waits]
        self.assertTrue(seconds, "An ordinary ready pull request must be polled")
        self.assertEqual(set(seconds), {60}, "Review polling must use one-minute intervals")
        self.assertGreaterEqual(sum(seconds), 39 * 60)
        self.assertLessEqual(sum(seconds), 40 * 60)
        self.assertLessEqual(len(gh_calls), 41)
        assert_action_sentence(self, result.stdout + result.stderr)

    def test_dependabot_without_an_exact_head_review_fails_fast_with_request_instructions(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job),
            dependabot=True,
            responses=[[review("previous-head-sha")]],
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(gh_calls), 1)
        self.assertEqual(
            waits, [], "Dependabot must not wait for a review that cannot be requested"
        )
        output = result.stdout + result.stderr
        self.assertRegex(output, r"(?i)request a Copilot review")
        self.assertRegex(output, r"(?i)rerun .*after .*record")

    def test_dependabot_passes_when_an_exact_head_copilot_review_is_already_recorded(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job), dependabot=True, responses=[[review(HEAD)]]
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(gh_calls), 1)
        self.assertEqual(waits, [])

    def test_github_read_failure_fails_with_a_next_action_instead_of_clean_success(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(run_step(self, job), gh_fails=True)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(gh_calls), 1)
        self.assertEqual(waits, [])
        assert_action_sentence(self, result.stdout + result.stderr)
