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
count="$(jq -r 'select(.outcome == "CATALOGUE" or .outcome == "EMPTY").mutants' "$RUNNER_TEMP/catalogue.jsonl")"
echo "mutants=$count" >> "$GITHUB_OUTPUT"
"""
BASELINE = """\
set -euo pipefail
pdm run python -m scripts.validation.mutation_coverage configure "$DOMAIN" --output "$RUNNER_TEMP/mutation-config"
export COVERAGE_PROCESS_START="$RUNNER_TEMP/mutation-config/.coveragerc"
arguments=(-p scripts.validation.mutation_probe -n 4 --dist worksteal --cov --cov-config="$COVERAGE_PROCESS_START" --cov-context=test --cov-fail-under=0 --cov-report= -x)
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
name="${DOMAIN}-${SHARD//\\//-}"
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
    "outputs": {"mutants": "${{ steps.catalogue.outputs.mutants }}"},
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
    "if": "needs.catalogue.outputs.mutants != '0'",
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
                "path": "${{ runner.temp }}/mutation-fragments/*.json",
                "if-no-files-found": "error",
                "retention-days": 1,
            },
        },
    ],
}


def mutation_step(name):
    steps = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())["jobs"][
        "mutation"
    ]["steps"]
    return next(step for step in steps if step.get("name") == name)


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
        verdict["steps"][0].pop("run")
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
                    "catalogue": CATALOGUE_JOB,
                    "baseline": BASELINE_JOB,
                    "mutation": {
                        "name": "mutation (${{ matrix.shard }})",
                        "needs": ["catalogue", "baseline"],
                        "if": "${{ !cancelled() && needs.catalogue.outputs.mutants != '0' }}",
                        "runs-on": "ubuntu-24.04",
                        "timeout-minutes": 300,
                        "strategy": {
                            "fail-fast": False,
                            "matrix": {
                                "shard": ["1/8", "2/8", "3/8", "4/8", "5/8", "6/8", "7/8", "8/8"]
                            },
                        },
                        "steps": [
                            CHECKOUT,
                            {"uses": "$/.github/actions/setup"},
                            {
                                "uses": "actions/download-artifact@PIN",
                                "id": "coverage",
                                "if": "needs.catalogue.outputs.mutants != '0' && needs.baseline.result == 'success'",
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
                                    "CATALOGUE_RESULT": "${{ needs.catalogue.result }}",
                                    "CATALOGUE_COUNT": "${{ needs.catalogue.outputs.mutants }}",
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
                    "verdict": {
                        "name": "mutation verdict",
                        "needs": ["catalogue", "baseline", "mutation"],
                        "if": "always()",
                        "runs-on": "ubuntu-24.04",
                        "timeout-minutes": 5,
                        "steps": [
                            {
                                "name": "Require complete mutation evidence or an empty catalogue",
                                "env": {
                                    "CATALOGUE_RESULT": "${{ needs.catalogue.result }}",
                                    "CATALOGUE_COUNT": "${{ needs.catalogue.outputs.mutants }}",
                                    "BASELINE_RESULT": "${{ needs.baseline.result }}",
                                    "MUTATION_RESULT": "${{ needs.mutation.result }}",
                                },
                                "shell": "bash",
                            }
                        ],
                    },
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
                },
            },
        )
        self.assertNotIn("mutation-monitor-twin", jobs)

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
                    "SHARD": "7/8",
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
                    "7/8",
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
        command = verdict["steps"][0]["run"]
        states = ("success", "failure", "cancelled", "skipped", "", "unknown")
        cases = [
            (catalogue, count, *results)
            for catalogue, count, results in product(
                states,
                ("0", "1", "700", "", "-1", "1.5", "unknown"),
                (("skipped", "skipped"), ("success", "success")),
            )
        ] + list(product(("success",), ("0", "1"), states, states))
        passing = {
            ("success", "0", "skipped", "skipped"),
            ("success", "1", "success", "success"),
            ("success", "700", "success", "success"),
        }
        for catalogue, count, baseline, mutation in cases:
            with self.subTest(
                catalogue=catalogue, count=count, baseline=baseline, mutation=mutation
            ):
                result = subprocess.run(  # noqa: S603 - execute the exact tracked scalar-result guard
                    ["/bin/bash", "-c", command],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                    env={
                        "PATH": os.environ["PATH"],
                        "CATALOGUE_RESULT": catalogue,
                        "CATALOGUE_COUNT": count,
                        "BASELINE_RESULT": baseline,
                        "MUTATION_RESULT": mutation,
                    },
                )
                accepted = (catalogue, count, baseline, mutation) in passing
                self.assertEqual(result.returncode == 0, accepted, result.stdout + result.stderr)
                if accepted and count == "0":
                    self.assertEqual(json.loads(result.stdout), {"outcome": "EMPTY", "mutants": 0})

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
  return "$PRODUCER_EXIT"
};
"""
        for domain, shard in (("unit", "1/4"), ("selftest", "1/8"), ("fixture", "1/1")):
            for exit_code in (0, 3):
                with (
                    self.subTest(domain=domain, exit_code=exit_code),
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
                        },
                    )
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    if exit_code:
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
