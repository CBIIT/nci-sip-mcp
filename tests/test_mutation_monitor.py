"""PR mutation evidence is required; the same workflow monitors main and scheduled diffs."""

# ruff: noqa: E501 - exact workflow snapshots retain literal shell commands and properties.

import json
import os
import subprocess
import sys
import unittest
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from fakes import workflow_yaml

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
CATALOGUE = """\
set -euo pipefail
pdm run mutation-gate --base "$BASE_SHA" --head "$HEAD_SHA" --catalogue-only | tee "$RUNNER_TEMP/catalogue.jsonl"
counts="$(jq -er 'select(.outcome == "CATALOGUE" or .outcome == "EMPTY") |
  [.mutants, (.tests // 0)] |
  if all(.[]; type == "number" and . >= 0 and . == floor) then @tsv
  else error("Invalid catalogue counts") end' "$RUNNER_TEMP/catalogue.jsonl")"
read -r mutants tests <<< "$counts"
{
  echo "mutants=$mutants"
  echo "tests=$tests"
  echo "work=$((mutants + tests))"
} >> "$GITHUB_OUTPUT"
"""
BASELINE = """\
set -euo pipefail
pdm run python -m scripts.validation.mutation_coverage configure "$DOMAIN" --output "$RUNNER_TEMP/mutation-config"
export COVERAGE_PROCESS_START="$RUNNER_TEMP/mutation-config/.coveragerc"
name="${DOMAIN}-${SHARD//\\//-}"
roster="$RUNNER_TEMP/mutation-fragments/$name.roster"
arguments=(-p scripts.validation.mutation_probe -p scripts.validation.mutation_baseline --mutmut-roster "$roster" -n 4 --dist worksteal --cov --cov-config="$COVERAGE_PROCESS_START" --cov-context=test --cov-fail-under=0 --cov-report= -x)
case "$DOMAIN" in
  unit)
    data="$PWD/.coverage"
    pdm run pytest "${arguments[@]}" --unit-shard "$SHARD"
    ;;
  selftest)
    data="$PWD/acceptance/.coverage"
    SELFTEST_SHARD="$SHARD" pdm run acceptance-selftest "${arguments[@]}"
    ;;
  fixture)
    data="$PWD/acceptance/.coverage"
    export NCI_SIP_ACCEPTANCE_MODE=fixture
    export NCI_SIP_ACCEPTANCE_REGISTRY_RELEASE=required
    export NCI_SIP_ACCEPTANCE_SECURITY_SERVER='python ../scripts/permissions_fixture.py'
    # shellcheck disable=SC2016 # The fixture harness expands this after supplying its index-code file.
    export NCI_SIP_ACCEPTANCE_PREPARE='nci-sip-mcp index-sample $(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")'
    pdm run acceptance "${arguments[@]}" --report=fixture.json
    ;;
  *) exit 2 ;;
esac
if [[ ! -s "$roster" ]]; then
  echo 'Missing clean Mutmut baseline roster' >&2
  exit 2
fi
pdm run python -m scripts.validation.mutation_coverage export "$DOMAIN" --data "$data" --shard "$SHARD" --output "$RUNNER_TEMP/mutation-fragments/$name.json"
echo "name=$name" >> "$GITHUB_OUTPUT"
"""
MUTATE = """\
set -euo pipefail
if [[ "$CATALOGUE_RESULT" != success ]] || ! [[ "$CATALOGUE_COUNT" =~ ^[0-9]+$ ]] ||
   [[ "$CATALOGUE_COUNT" == 0 || "$BASELINE_RESULT" != success || "$DOWNLOAD_RESULT" != success ]]; then
  echo '{"outcome":"INFRA","message":"Catalogue or same-run baseline producers did not complete successfully"}' | tee "$RUNNER_TEMP/mutation.jsonl"
  exit 2
fi
arguments=(--base "$BASE_SHA" --head "$HEAD_SHA" --shard "$SHARD" -n 2)
arguments+=(--coverage-dir "$RUNNER_TEMP/mutation-coverage")
pdm run mutation-gate "${arguments[@]}" | tee "$RUNNER_TEMP/mutation.jsonl"
"""
CHECKOUT = {
    "uses": "actions/checkout@PIN",
    "with": {
        "ref": "${{ inputs.head_sha || github.sha }}",
        "fetch-depth": 0,
        "persist-credentials": False,
    },
}
SELECTION_ENV = {
    "BASE_SHA": "${{ inputs.base_sha || github.event.before || 'HEAD^' }}",
    "HEAD_SHA": "${{ inputs.head_sha || github.sha }}",
}
CATALOGUE_JOB = {
    "name": "catalogue (main diff)",
    "runs-on": "ubuntu-24.04",
    "timeout-minutes": 15,
    "outputs": {
        "mutants": "${{ steps.catalogue.outputs.mutants }}",
        "tests": "${{ steps.catalogue.outputs.tests }}",
        "work": "${{ steps.catalogue.outputs.work }}",
    },
    "steps": [
        CHECKOUT,
        {"uses": "$/.github/actions/setup"},
        {
            "name": "Catalogue changed Python sites without executing tests",
            "id": "catalogue",
            "env": SELECTION_ENV,
            "shell": "bash",
            "run": CATALOGUE,
        },
    ],
}
BASELINE_JOB = {
    "name": "baseline ${{ matrix.domain }} (${{ matrix.shard }})",
    "needs": "catalogue",
    "if": "needs.catalogue.outputs.work != '0'",
    "runs-on": "ubuntu-24.04",
    "timeout-minutes": 30,
    "strategy": {
        "fail-fast": False,
        "matrix": {
            "include": [
                {"domain": "unit", "shard": "1/4"},
                {"domain": "unit", "shard": "2/4"},
                {"domain": "unit", "shard": "3/4"},
                {"domain": "unit", "shard": "4/4"},
                {"domain": "selftest", "shard": "1/8"},
                {"domain": "selftest", "shard": "2/8"},
                {"domain": "selftest", "shard": "3/8"},
                {"domain": "selftest", "shard": "4/8"},
                {"domain": "selftest", "shard": "5/8"},
                {"domain": "selftest", "shard": "6/8"},
                {"domain": "selftest", "shard": "7/8"},
                {"domain": "selftest", "shard": "8/8"},
                {"domain": "fixture", "shard": "1/1"},
            ]
        },
    },
    "steps": [
        CHECKOUT,
        {"uses": "$/.github/actions/setup"},
        {
            "name": "Run and export one successful baseline shard",
            "id": "baseline",
            "env": {
                "DOMAIN": "${{ matrix.domain }}",
                "SHARD": "${{ matrix.shard }}",
                "PYTHONPATH": "${{ github.workspace }}",
            },
            "shell": "bash",
            "run": BASELINE,
        },
        {
            "uses": "actions/upload-artifact@PIN",
            "with": {
                "name": "mutation-coverage-${{ steps.baseline.outputs.name }}",
                "path": (
                    "${{ runner.temp }}/mutation-fragments/*.json\n"
                    "${{ runner.temp }}/mutation-fragments/*.roster\n"
                ),
                "if-no-files-found": "error",
                "retention-days": 1,
            },
        },
    ],
}


RESOLVE = """\
set -euo pipefail
if [[ "$CATALOGUE_RESULT" != success || "$BASELINE_RESULT" != success || "$DOWNLOAD_RESULT" != success ]]; then
  echo '{"outcome":"INFRA","message":"Catalogue or same-run baseline producers did not complete successfully"}'
  exit 2
fi
pdm run mutation-gate --base "$BASE_SHA" --head "$HEAD_SHA" --coverage-dir "$RUNNER_TEMP/mutation-coverage" --catalogue-only --catalogue-output "$RUNNER_TEMP/catalogue.json" | tee "$RUNNER_TEMP/resolved.jsonl"
count="$(jq -er 'select(.outcome == "CATALOGUE" or .outcome == "EMPTY").mutants |
  select(type == "number" and . >= 0 and . == floor)' "$RUNNER_TEMP/resolved.jsonl")"
echo "mutants=$count" >> "$GITHUB_OUTPUT"
"""
REPORT = """\
set -euo pipefail
if [[ "$CATALOGUE_DOWNLOAD" != success ]] || ! [[ "$RESOLVED_COUNT" =~ ^(0|[1-9][0-9]*)$ ]] ||
   [[ "$RESOLVED_COUNT" != 0 && "$RESULTS_DOWNLOAD" != success ]]; then
  echo '{"outcome":"INFRA","message":"Resolved catalogue or native result downloads did not complete successfully"}' | tee "$RUNNER_TEMP/mutation-test-report.jsonl"
  exit 2
fi
pdm run python -m scripts.validation.mutation_test_report --base "$BASE_SHA" --head "$HEAD_SHA" --catalogue "$RUNNER_TEMP/mutation-catalogue/catalogue.json" --results "$RUNNER_TEMP/mutation-results" | tee "$RUNNER_TEMP/mutation-test-report.jsonl"
"""
VERDICT = """\
set -euo pipefail
if [[ "$CATALOGUE_RESULT" != success ]] || ! [[ "$CATALOGUE_COUNT" =~ ^(0|[1-9][0-9]*)$ ]] ||
   [[ "$CATALOGUE_COUNT" == 0 && ("$BASELINE_RESULT" != skipped || "$RESOLVED_RESULT" != skipped || "$MUTATION_RESULT" != skipped || "$REPORT_RESULT" != skipped) ]] ||
   [[ "$CATALOGUE_COUNT" != 0 && ("$BASELINE_RESULT" != success || "$RESOLVED_RESULT" != success || "$REPORT_RESULT" != success) ]] ||
   [[ "$CATALOGUE_COUNT" != 0 && ! "$RESOLVED_COUNT" =~ ^(0|[1-9][0-9]*)$ ]] ||
   [[ "$CATALOGUE_COUNT" != 0 && "$RESOLVED_COUNT" == 0 && "$MUTATION_RESULT" != skipped ]] ||
   [[ "$CATALOGUE_COUNT" != 0 && "$RESOLVED_COUNT" != 0 && "$MUTATION_RESULT" != success ]]; then
  echo '{"outcome":"INFRA","message":"Catalogue, baseline, resolver, mutation or test-report evidence is missing or unsuccessful"}' | tee -a "$RUNNER_TEMP/mutation-test-report.jsonl"
  exit 2
fi
if [[ "$CATALOGUE_COUNT" == 0 ]]; then
  echo '{"outcome":"EMPTY","mutants":0}' | tee -a "$RUNNER_TEMP/mutation-test-report.jsonl"
else
  echo 'All required baseline, resolved mutation and test-report producers succeeded.'
fi
"""
REPORT_READY = "${{ always() && needs.catalogue.result == 'success' && needs.baseline.result == 'success' && needs.resolved.result == 'success' }}"
REASON_INPUT = {
    "description": "Human-reviewed mutation-test-reasons block for exact-value tests",
    "required": False,
    "type": "string",
}
RESOLVED_JOB = {
    "name": "resolve catalogue from same-run coverage",
    "needs": ["catalogue", "baseline"],
    "if": "${{ !cancelled() && needs.catalogue.outputs.work != '0' }}",
    "runs-on": "ubuntu-24.04",
    "timeout-minutes": 15,
    "outputs": {"mutants": "${{ steps.catalogue.outputs.mutants }}"},
    "steps": [
        CHECKOUT,
        {"uses": "$/.github/actions/setup"},
        {
            "uses": "actions/download-artifact@PIN",
            "id": "coverage",
            "if": "needs.baseline.result == 'success'",
            "with": {
                "pattern": "mutation-coverage-*",
                "path": "${{ runner.temp }}/mutation-coverage",
                "merge-multiple": True,
            },
        },
        {
            "name": "Resolve changed-test sites without rerunning baselines",
            "id": "catalogue",
            "if": "always()",
            "env": {
                **SELECTION_ENV,
                "CATALOGUE_RESULT": "${{ needs.catalogue.result }}",
                "BASELINE_RESULT": "${{ needs.baseline.result }}",
                "DOWNLOAD_RESULT": "${{ steps.coverage.outcome }}",
            },
            "shell": "bash",
            "run": RESOLVE,
        },
        {
            "uses": "actions/upload-artifact@PIN",
            "with": {
                "name": "mutation-catalogue-${{ inputs.head_sha || github.sha }}",
                "path": "${{ runner.temp }}/catalogue.json",
                "if-no-files-found": "error",
                "retention-days": 30,
            },
        },
    ],
}
VERDICT_JOB = {
    "name": "mutation verdict",
    "needs": ["catalogue", "baseline", "resolved", "mutation"],
    "if": "always()",
    "runs-on": "ubuntu-24.04",
    "timeout-minutes": 5,
    "steps": [
        CHECKOUT,
        {"uses": "$/.github/actions/setup"},
        {
            "uses": "actions/download-artifact@PIN",
            "id": "catalogue",
            "if": REPORT_READY,
            "with": {
                "name": "mutation-catalogue-${{ inputs.head_sha || github.sha }}",
                "path": "${{ runner.temp }}/mutation-catalogue",
            },
        },
        {
            "uses": "actions/download-artifact@PIN",
            "id": "results",
            "if": "${{ always() && needs.catalogue.result == 'success' && needs.baseline.result == 'success' && needs.resolved.result == 'success' && needs.resolved.outputs.mutants != '0' }}",
            "with": {
                "pattern": "mutation-results-${{ inputs.head_sha || github.sha }}-*",
                "path": "${{ runner.temp }}/mutation-results",
                "merge-multiple": False,
            },
        },
        {
            "name": "Report observed kills for every changed test",
            "id": "report",
            "if": REPORT_READY,
            "env": {
                **SELECTION_ENV,
                "CATALOGUE_DOWNLOAD": "${{ steps.catalogue.outcome }}",
                "RESULTS_DOWNLOAD": "${{ steps.results.outcome }}",
                "RESOLVED_COUNT": "${{ needs.resolved.outputs.mutants }}",
                "MUTATION_TEST_REASONS": "${{ github.event.pull_request.body || inputs.test_reasons }}",
                "MUTATION_REPORT_MODE": "${{ (github.event_name == 'push' || github.event_name == 'schedule') && 'monitor' || 'required' }}",
            },
            "shell": "bash",
            "run": REPORT,
        },
        {
            "name": "Require complete mutation evidence or an empty catalogue",
            "if": "always()",
            "env": {
                "CATALOGUE_RESULT": "${{ needs.catalogue.result }}",
                "CATALOGUE_COUNT": "${{ needs.catalogue.outputs.work }}",
                "BASELINE_RESULT": "${{ needs.baseline.result }}",
                "RESOLVED_RESULT": "${{ needs.resolved.result }}",
                "RESOLVED_COUNT": "${{ needs.resolved.outputs.mutants }}",
                "MUTATION_RESULT": "${{ needs.mutation.result }}",
                "REPORT_RESULT": "${{ steps.report.outcome }}",
            },
            "shell": "bash",
            "run": VERDICT,
        },
        {
            "name": "Retain aggregate test report even on failure",
            "if": "always()",
            "uses": "actions/upload-artifact@PIN",
            "with": {
                "name": "mutation-test-report-${{ inputs.head_sha || github.sha }}",
                "path": "${{ runner.temp }}/mutation-test-report.jsonl",
                "if-no-files-found": "error",
                "retention-days": 30,
            },
        },
    ],
}


def monitor_step(job, name):
    steps = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())["jobs"][
        job
    ]["steps"]
    return next(step for step in steps if step.get("name") == name)


def mutation_step(name):
    return monitor_step("mutation", name)


class MutationMonitorTest(unittest.TestCase):
    def test_required_ci_waits_for_the_mutation_verdict(self):
        jobs = workflow_yaml((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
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
                "mutation",
            ],
        )

    def test_monitor_runs_main_diffs_and_scheduled_rechecks_without_ci_dependencies(self):
        monitor = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())
        verdict = monitor["jobs"].get("verdict")
        self.assertIsNotNone(verdict, "The reusable monitor needs one final fail-closed verdict")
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
                            },
                            "head_sha": {
                                "description": "Exact commit to catalogue and test",
                                "required": True,
                                "type": "string",
                            },
                            "test_reasons": REASON_INPUT,
                        }
                    },
                    "workflow_dispatch": {
                        "inputs": {
                            "base_sha": {
                                "description": "Ancestor commit for the monitored diff",
                                "required": True,
                                "type": "string",
                            },
                            "test_reasons": REASON_INPUT,
                        }
                    },
                },
                "permissions": {"contents": "read"},
                "jobs": {
                    "catalogue": CATALOGUE_JOB,
                    "baseline": BASELINE_JOB,
                    "resolved": RESOLVED_JOB,
                    "mutation": {
                        "name": "mutation (${{ matrix.shard }})",
                        "needs": ["catalogue", "baseline", "resolved"],
                        "if": "${{ !cancelled() && needs.resolved.result == 'success' && needs.resolved.outputs.mutants != '0' }}",
                        "runs-on": "ubuntu-24.04",
                        "timeout-minutes": 300,
                        "strategy": {
                            "fail-fast": False,
                            "matrix": {"shard": [f"{index}/32" for index in range(1, 33)]},
                        },
                        "steps": [
                            CHECKOUT,
                            {"uses": "$/.github/actions/setup"},
                            {
                                "uses": "actions/download-artifact@PIN",
                                "id": "coverage",
                                "if": "needs.resolved.result == 'success' && needs.baseline.result == 'success'",
                                "with": {
                                    "pattern": "mutation-coverage-*",
                                    "path": "${{ runner.temp }}/mutation-coverage",
                                    "merge-multiple": True,
                                },
                            },
                            {
                                "name": "Mutate every changed Python site",
                                "if": "always()",
                                "env": {
                                    **SELECTION_ENV,
                                    "SHARD": "${{ matrix.shard }}",
                                    "CATALOGUE_RESULT": "${{ needs.resolved.result }}",
                                    "CATALOGUE_COUNT": "${{ needs.resolved.outputs.mutants }}",
                                    "BASELINE_RESULT": "${{ needs.baseline.result }}",
                                    "DOWNLOAD_RESULT": "${{ steps.coverage.outcome }}",
                                },
                                "shell": "bash",
                                "run": MUTATE,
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
                                "uses": ("actions/upload-artifact@PIN"),
                                "with": {
                                    "name": "mutation-results-${{ inputs.head_sha || github.sha }}-${{ strategy.job-index }}",
                                    "path": (
                                        "tmp/mutation-runs/\n${{ runner.temp }}/mutation.jsonl\n"
                                    ),
                                    "if-no-files-found": "warn",
                                    "retention-days": 30,
                                },
                            },
                        ],
                    },
                    "verdict": VERDICT_JOB,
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

    def test_pr_and_dispatch_call_the_same_monitor_for_the_exact_diff(self):
        jobs = workflow_yaml((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        self.assertEqual(
            jobs.get("mutation"),
            {
                "if": "github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch'",
                "uses": "$/.github/workflows/mutation-monitor.yml",
                "with": {
                    "base_sha": "${{ github.event.pull_request.base.sha || inputs.base_sha }}",
                    "head_sha": "${{ github.event.pull_request.head.sha || github.sha }}",
                    "test_reasons": "${{ inputs.test_reasons }}",
                },
            },
        )
        self.assertNotIn("mutation-monitor-twin", jobs)

    def test_explicit_branch_dispatch_proves_mutmut_against_same_run_native_coverage(self):
        jobs = workflow_yaml((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        self.assertEqual(
            jobs.get("mutmut-proof"),
            {
                "name": "Mutmut proof (${{ matrix.domain }})",
                "needs": "mutation",
                "if": "${{ !cancelled() && github.event_name == 'workflow_dispatch' && inputs.mutmut_proof }}",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 10,
                "strategy": {
                    "fail-fast": False,
                    "matrix": {"domain": ["unit", "selftest", "fixture"]},
                },
                "steps": [
                    CHECKOUT | {"with": CHECKOUT["with"] | {"ref": "${{ github.sha }}"}},
                    {"uses": "$/.github/actions/setup"},
                    {
                        "uses": "actions/download-artifact@PIN",
                        "with": {
                            "pattern": "mutation-coverage-${{ matrix.domain }}-*",
                            "path": "${{ runner.temp }}/mutmut-coverage",
                            "merge-multiple": True,
                        },
                    },
                    {
                        "name": "Run stock Mutmut with the bridged test selection and check raw exits",
                        "env": {"DOMAIN": "${{ matrix.domain }}"},
                        "run": 'bash .github/scripts/mutmut-proof.sh "$DOMAIN" '
                        '"$RUNNER_TEMP/mutmut-coverage" "$RUNNER_TEMP/mutmut-proof"',
                    },
                    {
                        "uses": "actions/upload-artifact@PIN",
                        "if": "always()",
                        "with": {
                            "name": "mutmut-proof-${{ github.sha }}-${{ matrix.domain }}",
                            "path": "${{ runner.temp }}/mutmut-proof/evidence",
                            "if-no-files-found": "error",
                            "retention-days": 30,
                        },
                    },
                ],
            },
        )

    def test_missing_or_malformed_monitor_output_cannot_report_a_clean_summary(self):
        for content in (None, "{broken"):
            with self.subTest(content=content):
                result, summary = self.summarize(content)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("EMPTY", summary)

    def test_monitor_retains_output_without_hiding_the_producer_exit_status(self):
        command = mutation_step("Mutate every changed Python site")["run"]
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
                            "SHARD": "3/8",
                            "PRODUCER_EXIT": str(exit_code),
                            "CATALOGUE_RESULT": "success",
                            "CATALOGUE_COUNT": "1",
                            "BASELINE_RESULT": "success",
                            "DOWNLOAD_RESULT": "success",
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

    def test_failed_or_missing_baseline_evidence_refuses_without_launching_the_gate(self):
        command = mutation_step("Mutate every changed Python site")["run"]
        for catalogue, count, baseline, downloaded in (
            ("failure", "", "skipped", "skipped"),
            ("success", "unknown", "success", "success"),
            ("success", "0", "skipped", "skipped"),
            ("success", "1", "failure", "skipped"),
            ("success", "1", "success", "failure"),
            ("success", "1", "success", "skipped"),
        ):
            with (
                self.subTest(count=count, baseline=baseline, downloaded=downloaded),
                TemporaryDirectory() as directory,
            ):
                marker = Path(directory) / "gate-started"
                result = subprocess.run(  # noqa: S603 - fixed stub and tracked guard command
                    ["/bin/bash", "-c", 'pdm() { touch "$MARKER"; echo "{}"; };\n' + command],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                    env=os.environ
                    | {
                        "RUNNER_TEMP": directory,
                        "MARKER": str(marker),
                        "BASE_SHA": "base",
                        "HEAD_SHA": "head",
                        "SHARD": "3/8",
                        "CATALOGUE_RESULT": catalogue,
                        "CATALOGUE_COUNT": count,
                        "BASELINE_RESULT": baseline,
                        "DOWNLOAD_RESULT": downloaded,
                    },
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(
                    json.loads((Path(directory) / "mutation.jsonl").read_text()),
                    {
                        "outcome": "INFRA",
                        "message": "Catalogue or same-run baseline producers did not complete successfully",
                    },
                )
                self.assertFalse(marker.exists(), "a failed baseline triggered the gate")

    def test_each_mutant_shard_uses_the_same_run_fragments_and_two_workers(self):
        command = mutation_step("Mutate every changed Python site")["run"]
        with TemporaryDirectory() as directory:
            argv = Path(directory) / "argv"
            result = subprocess.run(  # noqa: S603 - fixed stub and tracked shard command
                [
                    "/bin/bash",
                    "-c",
                    'pdm() { printf "%s\\n" "$@" > "$ARGV"; echo \'{"outcome":"SUMMARY"}\'; };\n'
                    + command,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
                env=os.environ
                | {
                    "RUNNER_TEMP": directory,
                    "ARGV": str(argv),
                    "BASE_SHA": "base",
                    "HEAD_SHA": "head",
                    "SHARD": "7/32",
                    "CATALOGUE_RESULT": "success",
                    "CATALOGUE_COUNT": "700",
                    "BASELINE_RESULT": "success",
                    "DOWNLOAD_RESULT": "success",
                },
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"outcome": "SUMMARY"})
            self.assertEqual(
                argv.read_text().splitlines(),
                [
                    "run",
                    "mutation-gate",
                    "--base",
                    "base",
                    "--head",
                    "head",
                    "--shard",
                    "7/32",
                    "-n",
                    "2",
                    "--coverage-dir",
                    f"{directory}/mutation-coverage",
                ],
            )

    def test_final_verdict_accepts_only_empty_or_complete_successful_evidence(self):
        jobs = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())["jobs"]
        verdict = jobs.get("verdict")
        self.assertIsNotNone(verdict, "The reusable monitor needs one final fail-closed verdict")
        passing = {
            ("success", "0", "skipped", "skipped", "", "skipped", "skipped"),
            ("success", "1", "success", "success", "0", "skipped", "success"),
            ("success", "1", "success", "success", "1", "success", "success"),
            ("success", "700", "success", "success", "700", "success", "success"),
        }
        cases = self.verdict_cases(passing)
        # A positive resolved count is not required to equal the preflight work count.
        passing.update(row for row in cases if self.complete_verdict(row))
        for row in cases:
            with self.subTest(producers=row):
                result = self.verdict_result(row)
                accepted = row in passing
                self.assertEqual(result.returncode == 0, accepted, result.stdout + result.stderr)
                if accepted and row[1] == "0":
                    self.assertEqual(json.loads(result.stdout), {"outcome": "EMPTY", "mutants": 0})

    @staticmethod
    def verdict_cases(passing):
        states = ("success", "failure", "cancelled", "skipped", "", "unknown")
        cases = [
            (catalogue, count, *results)
            for catalogue, count, results in product(
                states,
                ("0", "1", "700", "", "-1", "1.5", "unknown"),
                (row[2:] for row in passing),
            )
        ]
        cases += [
            (*row[:index], value, *row[index + 1 :])
            for row, index, value in product(passing, (2, 3, 5, 6), states)
        ]
        cases += [
            (*row[:4], count, *row[5:])
            for row, count in product(passing, ("", "-1", "1.5", "01", "unknown"))
            if row[1] != "0"
        ]
        return cases

    @staticmethod
    def complete_verdict(row):
        catalogue, work, baseline, resolved, count, mutation, report = row
        return (
            catalogue == "success"
            and work in {"1", "700"}
            and (baseline, resolved, report) == ("success", "success", "success")
            and (count, mutation) in {("0", "skipped"), ("1", "success"), ("700", "success")}
        )

    @staticmethod
    def verdict_result(row):
        jobs = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())["jobs"]
        command = next(
            step["run"]
            for step in jobs["verdict"]["steps"]
            if step.get("name") == "Require complete mutation evidence or an empty catalogue"
        )
        names = (
            "CATALOGUE_RESULT",
            "CATALOGUE_COUNT",
            "BASELINE_RESULT",
            "RESOLVED_RESULT",
            "RESOLVED_COUNT",
            "MUTATION_RESULT",
            "REPORT_RESULT",
        )
        with TemporaryDirectory() as directory:
            return subprocess.run(  # noqa: S603 - exact tracked producer-status guard, isolated output
                ["/bin/bash", "-c", command],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
                env={"PATH": os.environ["PATH"], "RUNNER_TEMP": directory}
                | dict(zip(names, row, strict=True)),
            )

    def test_preflight_counts_changed_tests_as_work_without_running_coverage(self):
        command = monitor_step(
            "catalogue", "Catalogue changed Python sites without executing tests"
        )["run"]
        cases = (
            ({"outcome": "EMPTY", "mutants": 0}, "mutants=0\ntests=0\nwork=0\n"),
            ({"outcome": "CATALOGUE", "mutants": 3}, "mutants=3\ntests=0\nwork=3\n"),
            (
                {"outcome": "CATALOGUE", "mutants": 0, "tests": 2, "coverage_required": True},
                "mutants=0\ntests=2\nwork=2\n",
            ),
            (
                {"outcome": "CATALOGUE", "mutants": 3, "tests": 2, "coverage_required": True},
                "mutants=3\ntests=2\nwork=5\n",
            ),
            ({"outcome": "CATALOGUE", "mutants": -1}, None),
            ({"outcome": "CATALOGUE", "mutants": 0, "tests": "unknown"}, None),
        )
        for row, expected in cases:
            with self.subTest(row=row), TemporaryDirectory() as directory:
                root = Path(directory)
                result = subprocess.run(  # noqa: S603 - exact preflight wrapper and fixed fake CLI
                    [
                        "/bin/bash",
                        "-c",
                        'pdm() { printf "%s\\n" "$ROW"; printf "%s\\n" "$@" > "$ARGV"; };\n'
                        + command,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                    env=os.environ
                    | {
                        "RUNNER_TEMP": directory,
                        "GITHUB_OUTPUT": str(root / "output"),
                        "ARGV": str(root / "argv"),
                        "ROW": json.dumps(row),
                        "BASE_SHA": "base",
                        "HEAD_SHA": "head",
                    },
                )
                self.assertEqual(result.returncode == 0, expected is not None, result.stderr)
                self.assertEqual(
                    (root / "argv").read_text().splitlines(),
                    [
                        "run",
                        "mutation-gate",
                        "--base",
                        "base",
                        "--head",
                        "head",
                        "--catalogue-only",
                    ],
                )
                if expected is not None:
                    self.assertEqual((root / "output").read_text(), expected)
                else:
                    self.assertFalse((root / "output").exists())

    def test_resolver_reuses_coverage_and_freezes_zero_or_nonzero_catalogues(self):
        for count, exit_code in product((0, 5), (0, 2)):
            with self.subTest(count=count, exit_code=exit_code), TemporaryDirectory() as directory:
                root = Path(directory)
                result = self.resolver_result(root, count, exit_code)
                self.assertEqual(result.returncode, exit_code, result.stderr)
                self.assertEqual(
                    (root / "argv").read_text().splitlines(),
                    [
                        "run",
                        "mutation-gate",
                        "--base",
                        "base",
                        "--head",
                        "head",
                        "--coverage-dir",
                        f"{directory}/mutation-coverage",
                        "--catalogue-only",
                        "--catalogue-output",
                        f"{directory}/catalogue.json",
                    ],
                )
                if exit_code:
                    self.assertFalse((root / "output").exists())
                else:
                    self.assertEqual((root / "output").read_text(), f"mutants={count}\n")

    @staticmethod
    def resolver_result(root, count, exit_code, states=("success", "success", "success")):
        command = monitor_step(
            "resolved", "Resolve changed-test sites without rerunning baselines"
        )["run"]
        return subprocess.run(  # noqa: S603 - exact resolver guard and fake catalogue-only CLI
            [
                "/bin/bash",
                "-c",
                'pdm() { printf "%s\\n" "$@" > "$ARGV"; printf \'{"outcome":"CATALOGUE","mutants":%s}\\n\' "$COUNT"; return "$PRODUCER_EXIT"; };\n'
                + command,
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=os.environ
            | {
                "RUNNER_TEMP": str(root),
                "GITHUB_OUTPUT": str(root / "output"),
                "ARGV": str(root / "argv"),
                "COUNT": str(count),
                "PRODUCER_EXIT": str(exit_code),
                "BASE_SHA": "base",
                "HEAD_SHA": "head",
                "CATALOGUE_RESULT": states[0],
                "BASELINE_RESULT": states[1],
                "DOWNLOAD_RESULT": states[2],
            },
        )

    def test_resolver_refuses_invalid_producers_without_a_baseline_fallback(self):
        for index, state in product(range(3), ("failure", "cancelled", "skipped", "", "unknown")):
            states = ["success"] * 3
            states[index] = state
            with self.subTest(states=states), TemporaryDirectory() as directory:
                root = Path(directory)
                result = self.resolver_result(root, 1, 0, states)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(json.loads(result.stdout)["outcome"], "INFRA")
                self.assertFalse((root / "argv").exists())
                self.assertFalse((root / "output").exists())

    def test_report_requires_pr_and_dispatch_but_monitors_main_and_schedule(self):
        environment = monitor_step("verdict", "Report observed kills for every changed test")["env"]
        self.assertIn("MUTATION_REPORT_MODE", environment)
        expression = environment["MUTATION_REPORT_MODE"].removeprefix("${{ ").removesuffix(" }}")
        condition, _, choices = expression.rpartition(" && ")
        monitored, required = choices.split(" || ")
        condition = condition.replace("github.event_name", '"$EVENT_NAME"')
        command = (
            f'if [[ {condition} ]]; then printf "%s" {monitored}; else printf "%s" {required}; fi'
        )
        for event, expected in (
            ("pull_request", "required"),
            ("workflow_dispatch", "required"),
            ("push", "monitor"),
            ("schedule", "monitor"),
            ("workflow_call", "required"),
            ("unknown", "required"),
        ):
            with self.subTest(event=event):
                result = subprocess.run(  # noqa: S603 - tracked expression translated to Bash's equal/logical subset
                    ["/bin/bash", "-c", command],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                    env={"PATH": os.environ["PATH"], "EVENT_NAME": event},
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)

    def test_test_report_preserves_raw_reasons_results_and_failure_status(self):
        reasons = '<!-- mutation-test-reasons\n{"tests/foo.py::Test::test":"configuration: exact properties; $(false)"}\n-->'
        for count, exit_code, mode in product(("0", "1"), (0, 1, 2), ("required", "monitor")):
            with (
                self.subTest(count=count, exit_code=exit_code, mode=mode),
                TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                result = self.report_result(root, count, exit_code, reasons, mode=mode)
                self.assertEqual(result.returncode, exit_code, result.stderr)
                self.assertEqual(
                    (root / "mutation-test-report.jsonl").read_text(),
                    '{"outcome":"TEST_REPORT","status":"failed"}\n',
                )
                self.assertEqual((root / "reasons").read_text(), reasons)
                self.assertEqual((root / "mode").read_text(), mode)
                self.assertEqual(
                    (root / "argv").read_text().splitlines(),
                    [
                        "run",
                        "python",
                        "-m",
                        "scripts.validation.mutation_test_report",
                        "--base",
                        "base",
                        "--head",
                        "head",
                        "--catalogue",
                        f"{directory}/mutation-catalogue/catalogue.json",
                        "--results",
                        f"{directory}/mutation-results",
                    ],
                )

    @staticmethod
    def report_result(
        root, count, exit_code, reasons="", downloads=("success", "success"), mode="required"
    ):
        command = monitor_step("verdict", "Report observed kills for every changed test")["run"]
        return subprocess.run(  # noqa: S603 - exact report wrapper with fixed result producer
            [
                "/bin/bash",
                "-c",
                'pdm() { printf "%s\\n" "$@" > "$ARGV"; printf "%s" "$MUTATION_TEST_REASONS" > "$REASONS"; printf "%s" "$MUTATION_REPORT_MODE" > "$MODE"; echo \'{"outcome":"TEST_REPORT","status":"failed"}\'; return "$PRODUCER_EXIT"; };\n'
                + command,
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=os.environ
            | {
                "RUNNER_TEMP": str(root),
                "ARGV": str(root / "argv"),
                "REASONS": str(root / "reasons"),
                "MODE": str(root / "mode"),
                "PRODUCER_EXIT": str(exit_code),
                "MUTATION_TEST_REASONS": reasons,
                "MUTATION_REPORT_MODE": mode,
                "BASE_SHA": "base",
                "HEAD_SHA": "head",
                "RESOLVED_COUNT": count,
                "CATALOGUE_DOWNLOAD": downloads[0],
                "RESULTS_DOWNLOAD": downloads[1],
            },
        )

    def test_test_report_requires_downloads_except_results_for_zero_mutants(self):
        for count, downloads in (
            ("0", ("success", "skipped")),
            ("0", ("failure", "skipped")),
            ("1", ("success", "failure")),
            ("1", ("success", "skipped")),
            ("1", ("failure", "success")),
            ("", ("success", "success")),
            ("unknown", ("success", "success")),
        ):
            with self.subTest(count=count, downloads=downloads), TemporaryDirectory() as directory:
                root = Path(directory)
                result = self.report_result(root, count, 0, downloads=downloads)
                expected = count == "0" and downloads[0] == "success"
                self.assertEqual(result.returncode, 0 if expected else 2, result.stderr)
                self.assertEqual((root / "argv").exists(), expected)
                self.assertEqual(
                    json.loads((root / "mutation-test-report.jsonl").read_text())["outcome"],
                    "TEST_REPORT" if expected else "INFRA",
                )

    def test_baseline_wrapper_exports_only_after_success_for_each_domain(self):
        monitor = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())
        self.assertIn("baseline", monitor["jobs"], "the monitor has no shard producer")
        steps = monitor["jobs"]["baseline"]["steps"]
        command = next(step["run"] for step in steps if step.get("id") == "baseline")
        producer = """pdm() {
  if [[ "$2" == python ]]; then
    case "$5" in
      configure) mkdir -p "$RUNNER_TEMP/mutation-config"; touch "$RUNNER_TEMP/mutation-config/.coveragerc" ;;
      export) echo "$DOMAIN/$SHARD" > "$RUNNER_TEMP/exported" ;;
    esac
    return 0
  fi
  if [[ "$PRODUCER_EXIT" == 0 && "$WRITE_ROSTER" == 1 ]]; then
    while (( $# )); do
      if [[ "$1" == --mutmut-roster ]]; then
        mkdir -p "$(dirname "$2")"
        printf '{}\\n' > "$2"
        break
      fi
      shift
    done
  fi
  return "$PRODUCER_EXIT"
};
"""
        for domain, shard in (("unit", "1/4"), ("selftest", "1/8"), ("fixture", "1/1")):
            for exit_code, roster, expected in ((0, 1, 0), (3, 1, 3), (0, 0, 2)):
                with (
                    self.subTest(domain=domain, exit_code=exit_code, roster=roster),
                    TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    output = root / "output"
                    result = subprocess.run(  # noqa: S603 - cheap status canaries in the tracked Bash wrapper
                        ["/bin/bash", "-c", producer + command],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=10,
                        env=os.environ
                        | {
                            "RUNNER_TEMP": directory,
                            "GITHUB_OUTPUT": str(output),
                            "DOMAIN": domain,
                            "SHARD": shard,
                            "PRODUCER_EXIT": str(exit_code),
                            "WRITE_ROSTER": str(roster),
                        },
                    )
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if expected:
                        self.assertFalse((root / "exported").exists())
                        self.assertFalse(output.exists())
                    else:
                        self.assertEqual((root / "exported").read_text(), f"{domain}/{shard}\n")
                        self.assertEqual(
                            output.read_text(), f"name={domain}-{shard.replace('/', '-')}\n"
                        )

    def test_external_coverage_config_keeps_the_baseline_in_its_pytest_project(self):
        # The real pytest parser must load this project's root, import path and custom
        # option even though the baseline's generated coverage config lives elsewhere.
        steps = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())[
            "jobs"
        ]["baseline"]["steps"]
        command = next(step["run"] for step in steps if step.get("id") == "baseline")
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            (project / "src").mkdir(parents=True)
            (project / "tests").mkdir()
            (project / "pyproject.toml").write_text(
                '[tool.pytest.ini_options]\npythonpath = ["src"]\ntestpaths = ["tests"]\n'
            )
            (project / "src/measured.py").write_text("def value():\n    return 42\n")
            (project / "tests/test_value.py").write_text(
                "import measured\ndef test_value():\n    assert measured.value() == 42\n"
            )
            (project / "tests/conftest.py").write_text(
                "from pathlib import Path\ndef pytest_addoption(parser):\n"
                "    parser.addoption('--unit-shard')\ndef pytest_configure(config):\n"
                "    assert config.rootpath.resolve() == Path(__file__).resolve().parents[1]\n"
            )
            (root / "test_foreign.py").write_text(
                "def test_foreign():\n    assert False, 'outside the selected project'\n"
            )
            runner = root / "runner"
            runner.mkdir()
            template = root / "coverage-template"
            template.write_text(
                f"[run]\nsource = {project / 'src'}\nbranch = True\nparallel = True\n"
            )
            producer = """pdm() {
  if [[ "$2" == python ]]; then
    case "$5" in
      configure) mkdir -p "$RUNNER_TEMP/mutation-config"; cp "$TEMPLATE" "$RUNNER_TEMP/mutation-config/.coveragerc" ;;
      export) touch "$RUNNER_TEMP/exported" ;;
    esac
    return 0
  fi
  shift 2
  "$PYTHON" -m pytest "$@"
};
"""
            environment = {
                key: value for key, value in os.environ.items() if not key.startswith("COVERAGE_")
            }
            result = subprocess.run(  # noqa: S603 - tracked wrapper, real pytest, owned project/config
                ["/bin/bash", "-c", producer + command],
                cwd=project,
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
                env=environment
                | {
                    "RUNNER_TEMP": str(runner),
                    "TEMPLATE": str(template),
                    "PYTHON": sys.executable,
                    "PYTHONPATH": str(ROOT),
                    "DOMAIN": "unit",
                    "SHARD": "1/4",
                    "GITHUB_OUTPUT": str(runner / "output"),
                },
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((runner / "exported").exists())

    def summarize(self, content):
        command = mutation_step("Summarize survivors and execution evidence")["run"]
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
