"""The branch twin exercises real path selection and gates without publishing authority."""

import unittest
from pathlib import Path

import yaml

PATHS = """mkdir -p "$RUNNER_TEMP/advisory-paths"
cd "$RUNNER_TEMP/advisory-paths"
git init --initial-branch=main
git config user.name "Test role"
git config user.email "test@example.invalid"
git commit --allow-empty -m "test: initial"
base="$(git rev-parse HEAD)"
mkdir -p "$(dirname "$CHANGE_PATH")"
printf 'fixture\\n' > "$CHANGE_PATH"
git add -- "$CHANGE_PATH"
git commit -m "test: changed path"
head="$(git rev-parse HEAD)"
PYTHONPATH="$GITHUB_WORKSPACE" python3 -m scripts.ci_images \\
  pull_request "$base" "$head" >> "$GITHUB_OUTPUT"
"""

VERDICTS = """test "$ENFORCE" = "$EXPECTED_ENFORCE"
for kind in pip npm image; do
  set +e
  if [ "$kind" = image ]; then
    python3 -m scripts.image_scan "tests/fixtures/advisories/$kind-$FIXTURE.json" --enforce "$ENFORCE" > "$RUNNER_TEMP/$kind-gate.log" 2>&1
  else
    python3 -m scripts.advisory_gate "$kind" "tests/fixtures/advisories/$kind-$FIXTURE.json" --exit-code "$PRODUCER_EXIT" --enforce "$ENFORCE" > "$RUNNER_TEMP/$kind-gate.log" 2>&1
  fi
  gate_exit=$?
  set -e
  cat "$RUNNER_TEMP/$kind-gate.log"
  test "$gate_exit" = "$EXPECTED_STATUS"
  case "$FIXTURE" in
    found) grep -F 'publishing is blocked' "$RUNNER_TEMP/$kind-gate.log" ;;
    none) grep -F '0 finding(s)' "$RUNNER_TEMP/$kind-gate.log" ;;
    error) grep -F 'evidence' "$RUNNER_TEMP/$kind-gate.log" ;;
  esac
done
"""  # noqa: E501 - exact workflow commands, including the normal gate interfaces


class AdvisoryWorkflowTest(unittest.TestCase):
    def test_failed_selection_cannot_skip_the_required_audit_context(self):
        jobs = yaml.safe_load(Path(".github/workflows/audit.yml").read_text())["jobs"]
        self.assertEqual(
            {name: jobs[name].get("if") for name in ("pip-audit", "npm-audit")},
            {"pip-audit": "${{ !cancelled() }}", "npm-audit": "${{ !cancelled() }}"},
        )

    def test_branch_twin_has_exact_read_only_authority_and_fixed_policy_cases(self):
        jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"]
        self.assertEqual(
            jobs.get("advisory-policy"),
            {
                "name": "advisory policy twin (${{ matrix.case }})",
                "if": "github.event_name == 'workflow_dispatch'",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 5,
                "permissions": {"contents": "read"},
                "strategy": {
                    "fail-fast": False,
                    "matrix": {
                        "include": [
                            {
                                "case": "dependency-finding",
                                "path": "pyproject.toml",
                                "enforce": "true",
                                "fixture": "found",
                                "producer_exit": 1,
                                "expected_status": 1,
                            },
                            {
                                "case": "unrelated-finding",
                                "path": "docs/only.md",
                                "enforce": "false",
                                "fixture": "found",
                                "producer_exit": 1,
                                "expected_status": 0,
                            },
                            {
                                "case": "dependency-clean",
                                "path": "pyproject.toml",
                                "enforce": "true",
                                "fixture": "none",
                                "producer_exit": 0,
                                "expected_status": 0,
                            },
                            {
                                "case": "unrelated-clean",
                                "path": "docs/only.md",
                                "enforce": "false",
                                "fixture": "none",
                                "producer_exit": 0,
                                "expected_status": 0,
                            },
                            {
                                "case": "dependency-error",
                                "path": "pyproject.toml",
                                "enforce": "true",
                                "fixture": "error",
                                "producer_exit": 23,
                                "expected_status": 1,
                            },
                            {
                                "case": "unrelated-error",
                                "path": "docs/only.md",
                                "enforce": "false",
                                "fixture": "error",
                                "producer_exit": 23,
                                "expected_status": 1,
                            },
                        ]
                    },
                },
                "steps": [
                    {
                        "uses": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                        "with": {"persist-credentials": False},
                    },
                    {
                        "uses": "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
                        "with": {"python-version": "3.14"},
                    },
                    {
                        "name": "Select real dependency paths",
                        "id": "paths",
                        "env": {"CHANGE_PATH": "${{ matrix.path }}"},
                        "run": PATHS,
                    },
                    {
                        "name": "Require the fixed gate verdicts",
                        "env": {
                            "ENFORCE": "${{ steps.paths.outputs.dependencies }}",
                            "EXPECTED_ENFORCE": "${{ matrix.enforce }}",
                            "FIXTURE": "${{ matrix.fixture }}",
                            "PRODUCER_EXIT": "${{ matrix.producer_exit }}",
                            "EXPECTED_STATUS": "${{ matrix.expected_status }}",
                        },
                        "run": VERDICTS,
                    },
                ],
            },
        )

    def test_audit_reuses_the_complete_git_path_selector_without_extra_authority(self):
        jobs = yaml.safe_load(Path(".github/workflows/audit.yml").read_text())["jobs"]
        self.assertEqual(
            jobs.get("changes"),
            {
                "name": "advisory selection",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 5,
                "outputs": {"dependencies": "${{ steps.select.outputs.dependencies }}"},
                "steps": [
                    {
                        "uses": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                        "with": {"fetch-depth": 0, "persist-credentials": False},
                    },
                    {
                        "uses": "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
                        "with": {"python-version": "3.14"},
                    },
                    {
                        "name": "Select advisory enforcement from the event change set",
                        "id": "select",
                        "env": {
                            "EVENT_NAME": "${{ github.event_name }}",
                            "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
                            "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
                        },
                        "run": (
                            'python3 -m scripts.ci_images "$EVENT_NAME" "$BASE_SHA" "$HEAD_SHA" '
                            '>> "$GITHUB_OUTPUT"'
                        ),
                    },
                ],
            },
        )
