"""The same read-only Mutmut workflow gates PRs and monitors committed main diffs."""

# ruff: noqa: E501 - exact workflow contracts retain literal shell commands.

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fakes import workflow_yaml

ROOT = Path(__file__).resolve().parents[1]
MONITOR = workflow_yaml((ROOT / ".github/workflows/mutation-monitor.yml").read_text())
CI = workflow_yaml((ROOT / ".github/workflows/ci.yml").read_text())
SETUP = {"uses": "$/.github/actions/setup"}
CHECKOUT = {
    "uses": "actions/checkout@PIN",
    "with": {
        "ref": "${{ inputs.head_sha || github.sha }}",
        "fetch-depth": 0,
        "persist-credentials": False,
    },
}
REFS = {
    "BASE_SHA": "${{ inputs.base_sha || github.event.before || 'HEAD^' }}",
    "HEAD_SHA": "${{ inputs.head_sha || github.sha }}",
}
BASE_INPUT = {
    "description": "Ancestor commit for the monitored diff",
    "required": True,
    "type": "string",
}
COVERAGE_DOWNLOAD = {
    "uses": "actions/download-artifact@PIN",
    "with": {
        "pattern": "mutation-coverage-${{ matrix.domain }}-*",
        "path": "${{ runner.temp }}/mutation-coverage",
        "merge-multiple": True,
    },
}
SCOPE = """\
set -euo pipefail
pdm run python -m scripts.validation.mutmut_scope --base "$BASE_SHA" --head "$HEAD_SHA" | tee "$RUNNER_TEMP/mutation-scope.json"
count="$(jq -er '.files | select(type == "array") | map(select(.functions | length > 0)) | length' "$RUNNER_TEMP/mutation-scope.json")"
echo "files=$count" >> "$GITHUB_OUTPUT"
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
MUTATION = """\
set -euo pipefail
pdm run python -m scripts.validation.mutmut_run \\
  --base "$BASE_SHA" --head "$HEAD_SHA" --package "$PACKAGE" --domain "$DOMAIN" \\
  --shard "$MUTANT_SHARD" \\
  --coverage "$RUNNER_TEMP/mutation-coverage" --output "$RUNNER_TEMP/mutmut-evidence"
"""
VERDICT = """\
set -euo pipefail
if [[ "$SCOPE_RESULT" != success ]] || ! [[ "$SCOPE_FILES" =~ ^(0|[1-9][0-9]*)$ ]] ||
   [[ "$SCOPE_FILES" == 0 && "$MUTATION_RESULT" != skipped ]] ||
   [[ "$SCOPE_FILES" == 0 && "$PROOF_COVERAGE" == true && "$BASELINE_RESULT" != success ]] ||
   [[ "$SCOPE_FILES" == 0 && "$PROOF_COVERAGE" == false && "$BASELINE_RESULT" != skipped ]] ||
   [[ "$SCOPE_FILES" != 0 && ("$BASELINE_RESULT" != success || "$MUTATION_RESULT" != success || "$RESULTS_DOWNLOAD" != success) ]]; then
  echo '{"outcome":"INFRA","message":"Mutation scope, baseline or raw result producers did not complete as required"}' | tee "$RUNNER_TEMP/mutmut-verdict.jsonl"
  exit 2
fi
pdm run python -m scripts.validation.mutmut_gate \\
  --base "$BASE_SHA" --head "$HEAD_SHA" --results "$RUNNER_TEMP/mutmut-results" | tee "$RUNNER_TEMP/mutmut-verdict.jsonl"
"""


class MutationMonitorTest(unittest.TestCase):
    def test_exact_pr_and_monitor_entry_points_keep_the_same_read_only_gate(self):
        self.assertEqual(MONITOR["name"], "Mutation monitor")
        self.assertEqual(MONITOR["permissions"], {"contents": "read"})
        self.assertEqual(
            MONITOR[True],
            {
                "push": {"branches": ["main"]},
                "schedule": [{"cron": "41 7 * * 1"}],
                "workflow_call": {
                    "inputs": {
                        "base_sha": BASE_INPUT,
                        "head_sha": {
                            "description": "Exact commit to catalogue and test",
                            "required": True,
                            "type": "string",
                        },
                        "proof_coverage": {
                            "description": "Produce coverage for the bounded dispatch witnesses even with an empty scope",
                            "type": "boolean",
                            "default": False,
                        },
                    }
                },
                "workflow_dispatch": {"inputs": {"base_sha": BASE_INPUT}},
            },
        )
        self.assertEqual(set(MONITOR["jobs"]), {"scope", "baseline", "mutation", "verdict"})
        self.assertEqual(
            CI["jobs"]["mutation"],
            {
                "if": "github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch'",
                "uses": "$/.github/workflows/mutation-monitor.yml",
                "with": {
                    "base_sha": "${{ github.event.pull_request.base.sha || inputs.base_sha }}",
                    "head_sha": "${{ github.event.pull_request.head.sha || github.sha }}",
                    "proof_coverage": "${{ github.event_name == 'workflow_dispatch' && inputs.mutmut_proof }}",
                },
            },
        )

    def test_scope_and_baselines_preserve_exact_refs_and_shard_membership(self):
        self.assertEqual(
            MONITOR["jobs"]["scope"],
            {
                "name": "Select changed files and touched functions",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 15,
                "outputs": {"files": "${{ steps.scope.outputs.files }}"},
                "steps": [
                    CHECKOUT,
                    SETUP,
                    {
                        "name": "Measure exact committed scope without executing tests",
                        "id": "scope",
                        "env": REFS,
                        "shell": "bash",
                        "run": SCOPE,
                    },
                ],
            },
        )
        self.assertEqual(
            MONITOR["jobs"]["baseline"],
            {
                "name": "baseline ${{ matrix.domain }} (${{ matrix.shard }})",
                "needs": "scope",
                "if": "needs.scope.outputs.files != '0' || inputs.proof_coverage",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 30,
                "strategy": {
                    "fail-fast": False,
                    "matrix": {
                        "include": [
                            {"domain": domain, "shard": f"{i}/{count}"}
                            for domain, count in (("unit", 4), ("selftest", 8), ("fixture", 1))
                            for i in range(1, count + 1)
                        ]
                    },
                },
                "steps": [
                    CHECKOUT,
                    SETUP,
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
                            "path": "${{ runner.temp }}/mutation-fragments/*.json\n${{ runner.temp }}/mutation-fragments/*.roster\n",
                            "if-no-files-found": "error",
                            "retention-days": 1,
                        },
                    },
                ],
            },
        )

    def test_both_roots_use_all_three_domains_and_preserve_the_raw_results(self):
        self.assertEqual(
            MONITOR["jobs"]["mutation"],
            {
                "name": "Mutmut ${{ matrix.package }} (${{ matrix.domain }}, ${{ matrix.shard }})",
                "needs": ["scope", "baseline"],
                "if": "needs.scope.outputs.files != '0'",
                "runs-on": "ubuntu-24.04",
                "strategy": {
                    "fail-fast": False,
                    "matrix": {
                        "include": [
                            *(
                                {"package": "core", "domain": "unit", "shard": i}
                                for i in range(1, 3)
                            ),
                            *(
                                {"package": "core", "domain": "fixture", "shard": i}
                                for i in range(1, 7)
                            ),
                            {"package": "core", "domain": "selftest", "shard": 1},
                            *(
                                {"package": "acceptance", "domain": domain, "shard": 1}
                                for domain in ("unit", "selftest", "fixture")
                            ),
                        ],
                    },
                },
                "steps": [
                    CHECKOUT,
                    SETUP,
                    COVERAGE_DOWNLOAD,
                    {
                        "name": "Run Mutmut from same-run baseline evidence",
                        "env": REFS
                        | {
                            "PACKAGE": "${{ matrix.package }}",
                            "DOMAIN": "${{ matrix.domain }}",
                            "MUTANT_SHARD": "${{ matrix.shard }}",
                        },
                        "shell": "bash",
                        "run": MUTATION,
                    },
                    {
                        "uses": "actions/upload-artifact@PIN",
                        "if": "always()",
                        "with": {
                            "name": "mutmut-leg-${{ matrix.package }}-${{ matrix.domain }}-${{ matrix.shard }}",
                            "path": "${{ runner.temp }}/mutmut-evidence/",
                            "if-no-files-found": "error",
                            "retention-days": 30,
                        },
                    },
                ],
            },
        )

    def test_required_verdict_downloads_every_leg_and_retains_failure_evidence(self):
        self.assertEqual(
            MONITOR["jobs"]["verdict"],
            {
                "name": "mutation verdict",
                "needs": ["scope", "baseline", "mutation"],
                "if": "always()",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 5,
                "steps": [
                    CHECKOUT,
                    SETUP,
                    {
                        "uses": "actions/download-artifact@PIN",
                        "id": "results",
                        "if": "${{ always() && needs.mutation.result == 'success' }}",
                        "with": {
                            "pattern": "mutmut-leg-*",
                            "path": "${{ runner.temp }}/mutmut-results",
                            "merge-multiple": False,
                        },
                    },
                    {
                        "name": "Require complete raw-exit evidence",
                        "if": "always()",
                        "shell": "bash",
                        "run": VERDICT,
                        "env": REFS
                        | {
                            "SCOPE_RESULT": "${{ needs.scope.result }}",
                            "SCOPE_FILES": "${{ needs.scope.outputs.files }}",
                            "BASELINE_RESULT": "${{ needs.baseline.result }}",
                            "MUTATION_RESULT": "${{ needs.mutation.result }}",
                            "RESULTS_DOWNLOAD": "${{ steps.results.outcome }}",
                            "PROOF_COVERAGE": "${{ inputs.proof_coverage && 'true' || 'false' }}",
                        },
                    },
                    {
                        "uses": "actions/upload-artifact@PIN",
                        "if": "always()",
                        "with": {
                            "name": "mutmut-verdict-${{ inputs.head_sha || github.sha }}",
                            "path": "${{ runner.temp }}/mutmut-verdict.jsonl",
                            "if-no-files-found": "error",
                            "retention-days": 30,
                        },
                    },
                ],
            },
        )

    def test_explicit_branch_dispatch_proves_mutmut_against_same_run_native_coverage(self):
        jobs = CI["jobs"]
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
                    SETUP,
                    COVERAGE_DOWNLOAD
                    | {
                        "with": COVERAGE_DOWNLOAD["with"]
                        | {"path": "${{ runner.temp }}/mutmut-coverage"}
                    },
                    {
                        "name": "Run stock Mutmut with the bridged test selection and check raw exits",
                        "env": {"DOMAIN": "${{ matrix.domain }}"},
                        "run": 'bash .github/scripts/mutmut-proof.sh "$DOMAIN" "$RUNNER_TEMP/mutmut-coverage" "$RUNNER_TEMP/mutmut-proof"',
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

    def test_verdict_refuses_missing_producers_and_preserves_a_blocking_gate_exit(self):
        outcomes = {
            "SCOPE_RESULT": "success",
            "SCOPE_FILES": "1",
            "BASELINE_RESULT": "success",
            "MUTATION_RESULT": "success",
            "RESULTS_DOWNLOAD": "success",
            "PROOF_COVERAGE": "false",
        }
        cases = (
            ({}, 1, "TIMEOUT"),
            ({"MUTATION_RESULT": "cancelled"}, 2, "INFRA"),
            ({"RESULTS_DOWNLOAD": "skipped"}, 2, "INFRA"),
            (
                {"SCOPE_FILES": "0", "MUTATION_RESULT": "skipped", "BASELINE_RESULT": "skipped"},
                1,
                "TIMEOUT",
            ),
            (
                {"SCOPE_FILES": "0", "MUTATION_RESULT": "skipped", "PROOF_COVERAGE": "true"},
                1,
                "TIMEOUT",
            ),
            (
                {
                    "SCOPE_FILES": "0",
                    "MUTATION_RESULT": "skipped",
                    "PROOF_COVERAGE": "true",
                    "BASELINE_RESULT": "skipped",
                },
                2,
                "INFRA",
            ),
        )
        stub = """pdm() { echo '{"outcome":"TIMEOUT"}'; return 1; };\n"""
        for overrides, exit_code, outcome in cases:
            with self.subTest(overrides=overrides), TemporaryDirectory() as directory:
                result = subprocess.run(  # noqa: S603 - fixed owned workflow wrapper and canned producer
                    ["/bin/bash", "-c", stub + MONITOR["jobs"]["verdict"]["steps"][3]["run"]],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=os.environ
                    | outcomes
                    | overrides
                    | {"RUNNER_TEMP": directory, "BASE_SHA": "base", "HEAD_SHA": "head"},
                )
                self.assertEqual(result.returncode, exit_code, result.stderr)
                report = Path(directory, "mutmut-verdict.jsonl").read_text()
                self.assertEqual(report, result.stdout)
                self.assertEqual(json.loads(report)["outcome"], outcome)

    def test_baseline_keeps_real_pytest_project_and_publishes_its_roster(self):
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
            runner = root / "runner"
            runner.mkdir()
            template = root / "coverage-template"
            template.write_text(
                f"[run]\nsource = {project / 'src'}\nbranch = True\nparallel = True\n"
            )
            result = subprocess.run(  # noqa: S603 - tracked wrapper, real pytest, owned project/config
                ["/bin/bash", "-c", producer + MONITOR["jobs"]["baseline"]["steps"][2]["run"]],
                cwd=project,
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
                env={
                    key: value
                    for key, value in os.environ.items()
                    if not key.startswith("COVERAGE_")
                }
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
            self.assertEqual(
                set(json.loads((runner / "mutation-fragments/unit-1-4.roster").read_text())),
                {"tests/test_value.py::test_value"},
            )
