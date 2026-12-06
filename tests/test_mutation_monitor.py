"""The main mutation monitor cannot hold CI or its publication dependants."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = """\
set -euo pipefail
{
  echo '## Mutation monitor: survivors and execution evidence'
  echo '```json'
  jq -c 'select(.outcome == "SURVIVED" or .outcome == "NO_TESTS" or
    .outcome == "INFRA" or .outcome == "SUMMARY" or .outcome == "EMPTY")' \\
    "$RUNNER_TEMP/mutation.jsonl"
  echo '```'
} >> "$GITHUB_STEP_SUMMARY"
"""


class MutationMonitorTest(unittest.TestCase):
    def test_mutation_is_not_a_ci_job_or_a_required_dependency(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        self.assertNotIn("mutation", jobs, "Mutation must not affect CI's conclusion")
        self.assertEqual(
            jobs["required"]["needs"],
            [
                "changes",
                "companions",
                "documentation",
                "documentation-audit",
                "pages-package",
                "image",
                "quality",
                "test",
                "unit-coverage",
                "acceptance",
                "acceptance-http",
                "selftest",
                "coverage",
                "coverage-badges-render",
                "coverage-badges",
            ],
        )

    def test_monitor_runs_main_diffs_and_scheduled_rechecks_without_ci_dependencies(self):
        monitor = yaml.safe_load((ROOT / ".github/workflows/mutation-monitor.yml").read_text())
        self.assertEqual(
            monitor,
            {
                "name": "Mutation monitor",
                True: {
                    "push": {"branches": ["main"]},
                    "schedule": [{"cron": "41 7 * * 1"}],
                    "workflow_call": {
                        "inputs": {
                            "base_sha": {
                                "description": "Ancestor commit for the monitored diff",
                                "required": True,
                                "type": "string",
                            }
                        }
                    },
                    "workflow_dispatch": {
                        "inputs": {
                            "base_sha": {
                                "description": "Ancestor commit for the monitored diff",
                                "required": True,
                                "type": "string",
                            }
                        }
                    },
                },
                "permissions": {"contents": "read"},
                "jobs": {
                    "mutation": {
                        "name": "mutation (main diff)",
                        "runs-on": "ubuntu-24.04",
                        "timeout-minutes": 300,
                        "steps": [
                            {
                                "uses": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                                "with": {"fetch-depth": 0, "persist-credentials": False},
                            },
                            {"uses": "$/.github/actions/setup"},
                            {
                                "name": "Mutate every changed Python site",
                                "env": {
                                    "BASE_SHA": (
                                        "${{ github.event.before || inputs.base_sha || 'HEAD^' }}"
                                    ),
                                    "HEAD_SHA": "${{ github.sha }}",
                                },
                                "shell": "bash",
                                "run": (
                                    'set -euo pipefail\npdm run mutation-gate --base "$BASE_SHA" '
                                    '--head "$HEAD_SHA" --shard 1/1 -n 2 '
                                    '| tee "$RUNNER_TEMP/mutation.jsonl"\n'
                                ),
                            },
                            {
                                "name": "Summarize survivors and execution evidence",
                                "if": "always()",
                                "shell": "bash",
                                "run": SUMMARY,
                            },
                            {
                                "name": "Retain raw mutation results",
                                "if": "always()",
                                "uses": (
                                    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
                                ),
                                "with": {
                                    "name": "mutation-results-${{ github.sha }}",
                                    "path": (
                                        "tmp/mutation-runs/\n${{ runner.temp }}/mutation.jsonl\n"
                                    ),
                                    "if-no-files-found": "warn",
                                    "retention-days": 30,
                                },
                            },
                        ],
                    }
                },
            },
        )

    def test_summary_exposes_survivors_and_errors_but_not_killed_rows(self):
        rows = [
            {"outcome": name}
            for name in (
                "SURVIVED",
                "NO_TESTS",
                "INFRA",
                "SUMMARY",
                "EMPTY",
                "KILLED",
                "ALLOWLISTED",
            )
        ]
        result, summary = self.summarize("\n".join(map(json.dumps, rows)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            summary,
            "## Mutation monitor: survivors and execution evidence\n"
            "```json\n"
            + "\n".join(json.dumps(row, separators=(",", ":")) for row in rows[:5])
            + "\n```\n",
        )

    def test_branch_verifier_calls_the_same_monitor_without_publication_dependencies(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        self.assertEqual(
            jobs["mutation-monitor-twin"],
            {
                "if": "github.event_name == 'workflow_dispatch'",
                "uses": "$/.github/workflows/mutation-monitor.yml",
                "with": {"base_sha": "${{ inputs.base_sha }}"},
            },
        )

    def test_missing_or_malformed_monitor_output_cannot_report_a_clean_summary(self):
        for content in (None, "{broken"):
            with self.subTest(content=content):
                result, summary = self.summarize(content)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("EMPTY", summary)

    def test_monitor_retains_output_without_hiding_the_producer_exit_status(self):
        command = yaml.safe_load((ROOT / ".github/workflows/mutation-monitor.yml").read_text())[
            "jobs"
        ]["mutation"]["steps"][2]["run"]
        producer = 'pdm() { echo \'{"outcome":"INFRA"}\'; return "$PRODUCER_EXIT"; };\n'
        with TemporaryDirectory() as directory:
            for exit_code in (0, 1, 2):
                with self.subTest(exit_code=exit_code):
                    result = subprocess.run(  # noqa: S603 - fixed producer and workflow command
                        ["/bin/bash", "-c", producer + command],
                        env=os.environ
                        | {
                            "RUNNER_TEMP": directory,
                            "BASE_SHA": "base",
                            "HEAD_SHA": "head",
                            "PRODUCER_EXIT": str(exit_code),
                        },
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    self.assertEqual(
                        (Path(directory) / "mutation.jsonl").read_text(),
                        '{"outcome":"INFRA"}\n',
                    )

    def summarize(self, content):
        command = yaml.safe_load((ROOT / ".github/workflows/mutation-monitor.yml").read_text())[
            "jobs"
        ]["mutation"]["steps"][3]["run"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            summary = root / "summary.md"
            if content is not None:
                (root / "mutation.jsonl").write_text(content)
            result = subprocess.run(  # noqa: S603 - the exact fixed workflow summary
                ["/bin/bash", "-c", command],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                env=os.environ | {"RUNNER_TEMP": directory, "GITHUB_STEP_SUMMARY": str(summary)},
            )
            return result, summary.read_text()
