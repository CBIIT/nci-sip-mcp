"""The ready-PR check waits for a current, usable Copilot review."""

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
REVIEWER = "copilot-pull-request-reviewer[bot]"
HEAD = "current-head-sha"


def review(
    commit_id,
    body="Looks good",
    login=REVIEWER,
    submitted_at="2027-01-01T00:00:00Z",
    state="COMMENTED",
):
    return {
        "user": {"login": login},
        "commit_id": commit_id,
        "body": body,
        "state": state,
        "submitted_at": submitted_at,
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
        f"Exactly one workflow must define the {JOB_NAME!r} job check",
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


def workflow_event_payload(event_payload, draft, event_head, dependabot):
    if event_payload is not None:
        return event_payload
    return {
        "pull_request": {
            "number": 42,
            "draft": draft,
            "head": {"sha": event_head},
            "user": {"login": "dependabot[bot]" if dependabot else "contributor"},
        }
    }


def configure_optional_response(environment, name, response, *, encode_json=False):
    if response is None:
        environment.pop(name, None)
    else:
        environment[name] = json.dumps(response) if encode_json else response


def run_workflow_script(
    script,
    *,
    draft=False,
    event_head=HEAD,
    event_payload=None,
    live_head=HEAD,
    live_head_response=None,
    dependabot=False,
    responses=None,
    raw_review_response=None,
    gh_fails=False,
    gh_fail_route=None,
    review_pages=None,
):
    replacement_count = script.count("max_polls=40")
    if replacement_count != 1:
        raise AssertionError(
            "The extracted workflow script must contain exactly one max_polls=40 default"
        )
    script = script.replace("max_polls=40", "max_polls=3", 1)
    with tempfile.TemporaryDirectory() as temporary:
        temp = Path(temporary)
        binary = temp / "bin"
        binary.mkdir()
        gh_log = temp / "gh.jsonl"
        sleep_log = temp / "sleep.jsonl"
        counter = temp / "gh-counts.json"
        event_path = temp / "event.json"
        output_path = temp / "output"
        event = workflow_event_payload(event_payload, draft, event_head, dependabot)
        event_path.write_text(json.dumps(event), encoding="utf-8")
        (binary / "gh").write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, pathlib, sys\n"
            "arguments = sys.argv[1:]\n"
            "base = 'repos/' + os.environ['GITHUB_REPOSITORY'] + '/pulls'\n"
            "pull_paths = [arg.partition('?')[0].strip('/') for arg in arguments if base in arg]\n"
            "if any(path.endswith('/reviews') for path in pull_paths):\n"
            "    route = 'reviews'\n"
            "elif any(path.endswith('/pulls') or '/pulls/' in path for path in pull_paths):\n"
            "    route = 'head'\n"
            "else:\n"
            "    print('unexpected PR API read', file=sys.stderr)\n"
            "    raise SystemExit(2)\n"
            "log = pathlib.Path(os.environ['GH_LOG'])\n"
            "with log.open('a', encoding='utf-8') as stream:\n"
            "    stream.write(json.dumps({'route': route, 'arguments': arguments}) + '\\n')\n"
            "counter = pathlib.Path(os.environ['GH_COUNT'])\n"
            "counts = json.loads(counter.read_text()) if counter.exists() else {}\n"
            "index = counts.get(route, 0)\n"
            "counts[route] = index + 1\n"
            "counter.write_text(json.dumps(counts))\n"
            "if os.environ.get('GH_FAIL') == '1' or os.environ.get('GH_FAIL_ROUTE') == route:\n"
            "    print('simulated GitHub API read failure', file=sys.stderr)\n"
            "    raise SystemExit(1)\n"
            "if route == 'head':\n"
            "    response = os.environ.get('GH_LIVE_HEAD_RESPONSE')\n"
            "    if response is None:\n"
            "        response = json.dumps({'head': {'sha': os.environ['GH_LIVE_HEAD']}})\n"
            "    print(response)\n"
            "else:\n"
            "    raw_response = os.environ.get('GH_RAW_REVIEW_RESPONSE')\n"
            "    if raw_response is not None:\n"
            "        print(raw_response, end='')\n"
            "    else:\n"
            "        pages = json.loads(os.environ['GH_REVIEW_PAGES'])\n"
            "        if pages:\n"
            "            if '--paginate' in arguments:\n"
            "                selected = [item for page in pages for item in page]\n"
            "            else:\n"
            "                selected = pages[0]\n"
            "        else:\n"
            "            responses = json.loads(os.environ['GH_RESPONSES'])\n"
            "            selected = responses[min(index, len(responses) - 1)]\n"
            "        print(json.dumps(selected))\n",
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
                "GH_RESPONSES": json.dumps(responses if responses is not None else [[]]),
                "GH_REVIEW_PAGES": json.dumps(review_pages if review_pages is not None else []),
                "GH_LIVE_HEAD": live_head,
                "GH_FAIL": "1" if gh_fails else "0",
                "GH_FAIL_ROUTE": gh_fail_route or "",
                "SLEEP_LOG": str(sleep_log),
                "GITHUB_EVENT_PATH": str(event_path),
                "GITHUB_REPOSITORY": "example/project",
                "GITHUB_WORKSPACE": str(ROOT),
                "GITHUB_OUTPUT": str(output_path),
                "GITHUB_TOKEN": "fake-token",
                "GH_TOKEN": "fake-token",
            }
        )
        configure_optional_response(
            environment, "GH_LIVE_HEAD_RESPONSE", live_head_response, encode_json=True
        )
        configure_optional_response(environment, "GH_RAW_REVIEW_RESPONSE", raw_review_response)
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
    def test_poll_script_keeps_the_exact_forty_poll_default(self):
        _, _, job = workflow_and_job(self)
        script = run_step(self, job)

        self.assertRegex(
            script,
            r"(?m)^[ \t]*max_polls=40[ \t]*$",
            "The workflow script must set the production poll limit to exactly 40",
        )

    def test_check_is_read_only_ready_pr_only_and_cancels_older_pr_runs(self):
        _, workflow, job = workflow_and_job(self)
        self.assertEqual(job.get("timeout-minutes"), 41)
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
        self.assertEqual(job.get("if"), "github.event.pull_request.draft == false")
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

    def test_event_without_a_pull_request_number_fails_before_github_reads(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job),
            event_payload={
                "pull_request": {
                    "draft": False,
                    "head": {"sha": HEAD},
                    "user": {"login": "contributor"},
                }
            },
        )

        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual(gh_calls, [], "An event without a PR number must not call the PR API")
        self.assertEqual(waits, [])
        assert_action_sentence(self, output)

    def test_live_pull_request_without_head_sha_fails_without_review_polling(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job), live_head_response={"head": {}}
        )

        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual([call["route"] for call in gh_calls], ["head"])
        self.assertEqual(waits, [])
        assert_action_sentence(self, output)

    def test_invalid_review_list_responses_fail_without_polling(self):
        _, _, job = workflow_and_job(self)
        script = run_step(self, job)
        invalid_responses = {
            "non-array JSON": '{"message":"reviews unavailable"}',
            "empty response": "",
        }
        for description, response in invalid_responses.items():
            with self.subTest(response=description):
                result, gh_calls, waits = run_workflow_script(script, raw_review_response=response)

                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertEqual([call["route"] for call in gh_calls], ["head", "reviews"])
                self.assertEqual(waits, [], "Invalid review data must not be treated as pending")
                assert_action_sentence(self, output)

    def test_approved_and_changes_requested_exact_current_head_reviews_are_accepted(self):
        _, _, job = workflow_and_job(self)
        script = run_step(self, job)
        for state in ("APPROVED", "CHANGES_REQUESTED"):
            with self.subTest(state=state):
                result, gh_calls, waits = run_workflow_script(
                    script,
                    responses=[[review(HEAD, "Review recorded.", state=state)]],
                )

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual([call["route"] for call in gh_calls], ["head", "reviews"])
                self.assertEqual(waits, [])

    def test_only_a_non_refusal_review_on_the_live_head_completes_the_check(self):
        _, _, job = workflow_and_job(self)
        script = run_step(self, job)
        snapshots = [
            [review("previous-head-sha"), review(HEAD, login="another-reviewer")],
            [review(HEAD, "Error: unable to complete this review")],
            [review(HEAD)],
        ]
        result, gh_calls, waits = run_workflow_script(script, responses=snapshots)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        routes = [call["route"] for call in gh_calls]
        self.assertEqual(
            routes.count("reviews"),
            3,
            "Stale, non-Copilot, and refusal reviews must not finish the check",
        )
        self.assertEqual(routes.count("head"), 3, "The live PR head must be read for every poll")
        self.assertEqual(waits, [["60"], ["60"]])

    def test_refusal_bodies_are_ignored_but_ordinary_error_wording_is_accepted(self):
        _, _, job = workflow_and_job(self)
        refusal_bodies = [
            "Error: unable to complete this review",
            "<!-- ccr-overview-v2 -->\n \t\nError: unable to complete this review",
            (
                "<!-- ccr-overview-v2\n"
                "review metadata spans multiple lines\n"
                "-->\nError: unable to complete this review"
            ),
            "Copilot encountered an error. Please try again.",
            "Copilot encountered an error and was unable to review this pull request.",
            "Copilot wasn't able to review any files in this pull request.",
            "Copilot wasn’t able to review any files in this pull request.",  # noqa: RUF001
            "Copilot was unable to review this pull request.",
            "I encountered an error and was unable to review this pull request.",
            "I wasn't able to review any files in this pull request.",
            "I was unable to review this pull request.",
        ]
        accepted_bodies = [
            "Adds a retry when uploads failed to complete.",
            "The poller now reports that the job could not complete in time.",
            "Handles the case where EVS encountered an error and returns it unchanged.",
            "This PR rejects users who cannot review a form.",
            "Records when an automatic review failed or was refused.",
            "The maintainer encountered an error and was unable to review this pull request.",
            "The maintainer wasn't able to review any files in this pull request.",
            "The maintainer was unable to review this pull request.",
            (
                "Changes look good.\n\nFor context, an earlier attempt said: "
                "Copilot was unable to review this pull request."
            ),
            (
                "<!-- ccr-overview-v2 -->\n \t\nChanges look good.\n\nFor context, "
                "an earlier attempt said: Copilot was unable to review this pull request."
            ),
            (
                "<!-- ccr-overview-v2 -->\nLooks good.\n\n"
                "<!-- later review context -->\n> Error: unable to complete this review"
            ),
        ]
        script = run_step(self, job)
        for body in refusal_bodies:
            with self.subTest(refusal_body=body):
                result, gh_calls, waits = run_workflow_script(
                    script,
                    responses=[
                        [review(HEAD, body)],
                        [review(HEAD, "Approval recommended.")],
                    ],
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                routes = [call["route"] for call in gh_calls]
                self.assertEqual(routes.count("reviews"), 2)
                self.assertEqual(routes.count("head"), 2)
                self.assertEqual(waits, [["60"]])

        ordinary_error = "Approval recommended. The CLI now prints error: before each message."
        result, gh_calls, waits = run_workflow_script(
            script, responses=[[review(HEAD, ordinary_error)]]
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([call["route"] for call in gh_calls], ["head", "reviews"])
        self.assertEqual(waits, [])

        for body in accepted_bodies:
            with self.subTest(accepted_body=body):
                result, gh_calls, waits = run_workflow_script(
                    script, responses=[[review(HEAD, body)]]
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                routes = [call["route"] for call in gh_calls]
                self.assertEqual(routes.count("reviews"), 1)
                self.assertEqual(routes.count("head"), 1)
                self.assertEqual(waits, [])

    def test_matching_review_on_second_page_is_found_only_when_reviews_are_paginated(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job),
            review_pages=[
                [review("previous-head-sha")],
                [review(HEAD)],
            ],
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        review_calls = [call for call in gh_calls if call["route"] == "reviews"]
        self.assertEqual(len(review_calls), 1)
        self.assertIn("--paginate", review_calls[0]["arguments"])
        self.assertEqual([call["route"] for call in gh_calls], ["head", "reviews"])
        self.assertEqual(waits, [])

    def test_dismissed_and_pending_reviews_do_not_complete_the_check(self):
        _, _, job = workflow_and_job(self)
        script = run_step(self, job)
        for state in ("DISMISSED", "PENDING"):
            with self.subTest(state=state):
                result, gh_calls, waits = run_workflow_script(
                    script,
                    responses=[[review(HEAD, state=state)], [review(HEAD)]],
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                routes = [call["route"] for call in gh_calls]
                self.assertEqual(routes.count("reviews"), 2)
                self.assertEqual(routes.count("head"), 2)
                self.assertEqual(waits, [["60"]])

    def test_bare_reviewer_login_is_not_the_copilot_bot(self):
        _, _, job = workflow_and_job(self)
        snapshots = [
            [review(HEAD, login="copilot-pull-request-reviewer")],
            [review(HEAD)],
        ]
        result, gh_calls, waits = run_workflow_script(run_step(self, job), responses=snapshots)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        routes = [call["route"] for call in gh_calls]
        self.assertEqual(routes.count("reviews"), 2)
        self.assertEqual(routes.count("head"), 2)
        self.assertEqual(waits, [["60"]])

    def test_latest_same_head_review_wins_even_when_submitted_at_order_differs_from_api_order(self):
        _, _, job = workflow_and_job(self)
        earlier = "2027-01-01T00:00:00Z"
        later = "2027-01-02T00:00:00Z"
        cases = (
            (
                "later approval supersedes refusal",
                [
                    review(
                        HEAD,
                        "Approval recommended.",
                        submitted_at=later,
                    ),
                    review(
                        HEAD,
                        "Copilot encountered an error. Please try again.",
                        submitted_at=earlier,
                    ),
                ],
                True,
            ),
            (
                "later refusal supersedes approval",
                [
                    review(HEAD, "Approval recommended.", submitted_at=earlier),
                    review(
                        HEAD,
                        "Copilot wasn't able to review any files in this pull request.",
                        submitted_at=later,
                    ),
                ],
                False,
            ),
        )
        script = run_step(self, job)
        for name, reviews, should_pass in cases:
            with self.subTest(case=name):
                result, gh_calls, waits = run_workflow_script(script, responses=[reviews])
                if should_pass:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                routes = [call["route"] for call in gh_calls]
                self.assertEqual(routes.count("head"), routes.count("reviews"))
                if should_pass:
                    self.assertEqual(routes.count("reviews"), 1)
                    self.assertEqual(waits, [])
                else:
                    self.assertTrue(waits)
                    self.assertEqual({wait[0] for wait in waits}, {"60"})
                    self.assertLessEqual(sum(int(wait[0]) for wait in waits), 3 * 60)
                    assert_action_sentence(self, result.stdout + result.stderr)

    def test_old_event_head_review_does_not_pass_against_the_new_live_pr_head(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job),
            event_head="event-head-sha",
            live_head=HEAD,
            responses=[[review("event-head-sha")], [review(HEAD)]],
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        routes = [call["route"] for call in gh_calls]
        self.assertEqual(routes.count("head"), 2)
        self.assertEqual(routes.count("reviews"), 2)
        self.assertEqual(waits, [["60"]])

    def test_ordinary_review_timeout_uses_three_fake_cycles_and_reports_next_action(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(run_step(self, job), responses=[[]])
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        routes = [call["route"] for call in gh_calls]
        self.assertEqual(routes.count("reviews"), 3)
        self.assertEqual(routes.count("head"), 3)
        self.assertEqual(waits, [["60"], ["60"]])
        assert_action_sentence(self, result.stdout + result.stderr)

    def test_dependabot_without_an_exact_head_review_fails_fast_with_request_instructions(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job),
            dependabot=True,
            responses=[[review("previous-head-sha")]],
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        routes = [call["route"] for call in gh_calls]
        self.assertEqual(routes.count("reviews"), 1)
        self.assertEqual(routes.count("head"), 1)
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
        routes = [call["route"] for call in gh_calls]
        self.assertEqual(routes.count("reviews"), 1)
        self.assertEqual(routes.count("head"), 1)
        self.assertEqual(waits, [])

    def test_github_read_failure_fails_with_a_next_action_instead_of_clean_success(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(run_step(self, job), gh_fails=True)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(gh_calls), 1)
        self.assertEqual(waits, [])
        assert_action_sentence(self, result.stdout + result.stderr)

    def test_reviews_endpoint_failure_after_live_head_read_fails_without_waiting(self):
        _, _, job = workflow_and_job(self)
        result, gh_calls, waits = run_workflow_script(
            run_step(self, job),
            gh_fail_route="reviews",
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([call["route"] for call in gh_calls], ["head", "reviews"])
        self.assertEqual(waits, [])
        assert_action_sentence(self, result.stdout + result.stderr)
