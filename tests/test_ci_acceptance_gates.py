"""Both fixture runs of the acceptance suite run its gates, neither is given a secret, and every
parallel run steals work."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import github_setup as module

from fakes import workflow_yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
FIXTURE_STEP = "Run the suite against the fixtures"
# The permission gates (X-25 to X-28) run only with a security server; without one they are
# unrun, and an unrun gate leaves every tool INCOMPLETE (#265).
FIXTURE_ENV = {
    "NCI_SIP_ACCEPTANCE_REGISTRY_RELEASE": "required",
    "NCI_SIP_ACCEPTANCE_SECURITY_SERVER": "python ../scripts/permissions_fixture.py",
    "NCI_SIP_ACCEPTANCE_PREPARE": (
        'nci-sip-mcp index-sample $(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")'
    ),
}


LIVE_STEP = "Run the suite against the live services"


def jobs(workflow):
    return workflow_yaml((WORKFLOWS / workflow).read_text())["jobs"]


def step(workflow, job, name):
    steps = jobs(workflow)[job]["steps"]
    (found,) = [step for step in steps if step.get("name") == name]
    return found


def fixture_env(workflow, job):
    return step(workflow, job, FIXTURE_STEP)["env"]


def suite_line(workflow, job, name):
    """The line of a step that runs the suite."""

    (line,) = [
        line.strip()
        for line in step(workflow, job, name)["run"].splitlines()
        if "pdm run acceptance " in line
    ]
    return line


class AcceptanceGateWorkflowTest(unittest.TestCase):
    def test_weekly_live_workflow_keeps_the_schedule_and_bounded_serial_job(self):
        workflow = workflow_yaml((WORKFLOWS / "acceptance-live.yml").read_text())
        self.assertEqual(
            workflow.get("on", workflow.get(True)),  # PyYAML 1.1 reads unquoted on as True.
            {"workflow_dispatch": {}, "schedule": [{"cron": "41 6 * * 1"}]},
        )
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(
            workflow["concurrency"],
            {"group": "acceptance-live-${{ github.ref }}", "cancel-in-progress": True},
        )
        job = workflow["jobs"]["acceptance-live"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertEqual(job["timeout-minutes"], 10)
        self.assertEqual(
            [entry.get("name", entry.get("uses")) for entry in job["steps"]],
            [
                "actions/checkout@PIN",
                "$/.github/actions/setup",
                "Record the network location",
                FIXTURE_STEP,
                LIVE_STEP,
                "Compare the live outcomes with the fixture outcomes",
                "Check every anonymous Shared SI query contract",
                "Render the combined per-tool report",
                "actions/upload-artifact@PIN",
            ],
        )

    def test_ratchet_creates_its_base_directory_and_preserves_the_checker_exit(self):
        command = step("ci.yml", "acceptance", "Compare the outcomes with the expected ones")["run"]
        expected = (WORKFLOWS.parents[1] / "acceptance/expected/fixture.json").read_bytes()
        for checker_exit in (0, 17):
            with self.subTest(checker_exit=checker_exit), TemporaryDirectory() as directory:
                root = Path(directory)
                baseline = root / "acceptance/expected/fixture.json"
                baseline.parent.mkdir(parents=True)
                baseline.write_bytes(expected)
                environment = os.environ | {
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_AUTHOR_NAME": "Ratchet fixture",
                    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                    "GIT_COMMITTER_NAME": "Ratchet fixture",
                    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                }
                for arguments in (
                    ("init", "--initial-branch=main", "--template="),
                    ("add", "acceptance/expected/fixture.json"),
                    ("commit", "-m", "test: fixture baseline"),
                ):
                    subprocess.run(  # noqa: S603 - fixed Git setup in an owned empty repository
                        [shutil.which("git"), *arguments],
                        cwd=root,
                        env=environment,
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=10,
                    )
                base = subprocess.check_output(  # noqa: S603 - the owned baseline commit
                    [shutil.which("git"), "rev-parse", "HEAD"],
                    cwd=root,
                    env=environment,
                    text=True,
                    timeout=10,
                ).strip()
                baseline.write_text('{"different": true}\n')
                result = subprocess.run(  # noqa: S603 - actual fixed workflow, controlled checker
                    [
                        "/bin/bash",
                        "-euo",
                        "pipefail",
                        "-c",
                        'pdm() { echo "checker output"; return "$CHECKER_EXIT"; };\n' + command,
                    ],
                    cwd=root,
                    env=environment
                    | {
                        "EVENT_NAME": "pull_request",
                        "PR_BASE_SHA": base,
                        "DISPATCH_BASE_SHA": "",
                        "GITHUB_STEP_SUMMARY": str(root / "summary"),
                        "CHECKER_EXIT": str(checker_exit),
                    },
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                self.assertEqual(result.returncode, checker_exit, result.stderr)
                self.assertEqual((root / "tmp/base-fixture.json").read_bytes(), expected)

    def test_fixture_ratchet_uses_the_event_or_ancestry_checked_dispatch_base(self):
        compare = step("ci.yml", "acceptance", "Compare the outcomes with the expected ones")
        self.assertEqual(
            compare,
            {
                "name": "Compare the outcomes with the expected ones",
                "if": "${{ always() && hashFiles('acceptance/fixture.json') != '' }}",
                "env": {
                    "EVENT_NAME": "${{ github.event_name }}",
                    "PR_BASE_SHA": "${{ github.event.pull_request.base.sha }}",
                    "DISPATCH_BASE_SHA": "${{ inputs.base_sha }}",
                },
                "run": "status=0\n"
                "arguments=()\n"
                'if [ "$EVENT_NAME" = "pull_request" ] || '
                '[ "$EVENT_NAME" = "workflow_dispatch" ]; then\n'
                '  if [ "$EVENT_NAME" = "pull_request" ]; then '
                'BASE_SHA="$PR_BASE_SHA"; else BASE_SHA="$DISPATCH_BASE_SHA"; fi\n'
                '  if ! [[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ ]]; then\n'
                '    echo "::error title=Invalid base SHA::Supply a full lowercase '
                '40-character commit SHA."\n'
                "    exit 1\n"
                "  fi\n"
                '  if ! git cat-file -e "$BASE_SHA^{commit}" 2>/dev/null; then\n'
                '    echo "::error title=Unknown base commit::$BASE_SHA is not available '
                'in this checkout."\n'
                "    exit 1\n"
                "  fi\n"
                '  if [ "$(git cat-file -t "$BASE_SHA")" != "commit" ]; then\n'
                '    echo "::error title=Base is not a commit object::$BASE_SHA must identify '
                'a commit object directly."\n'
                "    exit 1\n"
                "  fi\n"
                '  if ! git merge-base --is-ancestor "$BASE_SHA" HEAD; then\n'
                '    echo "::error title=Base is not an ancestor::$BASE_SHA must be an '
                'ancestor of HEAD."\n'
                "    exit 1\n"
                "  fi\n"
                "  mkdir -p tmp\n"
                '  git show "$BASE_SHA:acceptance/expected/fixture.json" > tmp/base-fixture.json\n'
                "  arguments=(--base tmp/base-fixture.json "
                '--base-sha "$BASE_SHA" '
                "--approvals acceptance/expected/regressions.yaml)\n"
                "fi\n"
                "pdm run acceptance-expected check acceptance/fixture.json "
                '"${arguments[@]}" > acceptance/difference.md || status=$?\n'
                '{ echo "### Outcomes against acceptance/expected/fixture.json"; echo; '
                'cat acceptance/difference.md; } >> "$GITHUB_STEP_SUMMARY"\n'
                "cat acceptance/difference.md\n"
                'exit "$status"\n',
            },
        )

    def test_fixture_execution_keeps_validation_and_reports_without_mutation_plumbing(self):
        job = jobs("ci.yml")["acceptance"]
        self.assertEqual(
            [entry.get("name", entry.get("uses")) for entry in job["steps"]],
            [
                "actions/checkout@PIN",
                "$/.github/actions/setup",
                FIXTURE_STEP,
                "Compare the outcomes with the expected ones",
                "Render the per-tool report",
                "actions/upload-artifact@PIN",
            ],
        )
        self.assertEqual(
            step("ci.yml", "acceptance", FIXTURE_STEP),
            {
                "name": FIXTURE_STEP,
                "env": FIXTURE_ENV | {"PYTHONPATH": "${{ github.workspace }}"},
                "run": 'status=0\nstarted="$(date +%s)"\n'
                "pdm run acceptance -n auto --dist worksteal --report=fixture.json || status=$?\n"
                "seconds=$(( $(date +%s) - started ))\n"
                'echo "Fixture run: ${seconds} s of the 600 s limit, exit status ${status}." '
                '>> "$GITHUB_STEP_SUMMARY"\n'
                'if [ "$seconds" -ge 420 ]; then\n'
                '  echo "::warning title=The acceptance run is slow::It took ${seconds} s; '
                'shard it before the 10-minute limit."\nfi\n'
                'if [ "$status" -gt 1 ]; then\n'
                '  echo "::error title=The acceptance run did not finish::pytest exited with '
                'status ${status}."\n  exit "$status"\nfi\n'
                "if [ ! -s acceptance/fixture.json ]; then\n"
                '  echo "::error title=No report::The run wrote no acceptance/fixture.json."\n'
                "  exit 1\nfi\n",
            },
        )

    def test_ci_selftest_job_runs_all_shards_without_overrides(self):
        job = jobs("ci.yml")["selftest"]
        self.assertEqual(
            job["strategy"],
            {
                "fail-fast": False,
                "matrix": {
                    "shard": [
                        "1/8",
                        "2/8",
                        "3/8",
                        "4/8",
                        "5/8",
                        "6/8",
                        "7/8",
                        "8/8",
                    ]
                },
            },
        )
        self.assertEqual(job.get("env", {}), {})
        self.assertEqual(job.get("if", ""), "")
        self.assertEqual(job.get("needs", []), [])
        (run,) = [
            entry
            for entry in job["steps"]
            if entry.get("run", "").startswith("pdm run acceptance-selftest ")
        ]
        self.assertEqual(
            run,
            {
                "run": "pdm run acceptance-selftest --cov-fail-under=0 --cov-report= "
                "--junitxml=tmp/test-results/selftest.xml",
                "env": {
                    "PYTHONPATH": "${{ github.workspace }}",
                    "SELFTEST_SHARD": "${{ matrix.shard }}",
                },
            },
        )
        self.assertEqual(
            [entry.get("name", entry.get("uses", entry.get("run"))) for entry in job["steps"]],
            [
                "actions/checkout@PIN",
                "$/.github/actions/setup",
                (
                    "pdm run acceptance-selftest --cov-fail-under=0 --cov-report= "
                    "--junitxml=tmp/test-results/selftest.xml"
                ),
                "Summarize test results",
                "Upload test results",
                "actions/upload-artifact@PIN",
            ],
        )

    def test_anonymous_ssis_contract_step_always_attempts_and_preserves_failure(self):
        uploads = [
            step
            for step in jobs("acceptance-live.yml")["acceptance-live"]["steps"]
            if step.get("uses", "").startswith("actions/upload-artifact@")
        ]
        self.assertEqual(
            uploads,
            [
                {
                    "uses": "actions/upload-artifact@PIN",
                    "if": "always()",
                    "with": {
                        "name": "acceptance-live",
                        "path": "acceptance/fixture.json\nacceptance/live.json\n"
                        "acceptance/report.md\nacceptance/network.md\n"
                        "acceptance/drift.md\nacceptance/ssis-contracts.json\n",
                        "if-no-files-found": "warn",
                        "retention-days": 30,
                    },
                }
            ],
        )
        workflow = workflow_yaml((WORKFLOWS / "acceptance-live.yml").read_text())
        job = workflow["jobs"]["acceptance-live"]
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(job.get("permissions"), None)
        self.assertEqual(job.get("env", {}), {})
        self.assertEqual(job.get("if"), None)
        self.assertEqual(job.get("needs"), None)
        self.assertEqual(
            step(
                "acceptance-live.yml",
                "acceptance-live",
                "Check every anonymous Shared SI query contract",
            ),
            {
                "name": "Check every anonymous Shared SI query contract",
                "if": "${{ !cancelled() }}",
                "run": "status=0\n"
                "pdm run python -m scripts.ssis_contracts > "
                "acceptance/ssis-contracts.json || status=$?\n"
                "{ echo '### Shared SI query contracts'; echo; "
                "cat acceptance/ssis-contracts.json; } "
                '>> "$GITHUB_STEP_SUMMARY"\nexit "$status"\n',
            },
        )

    def test_live_placeholders_are_absent_and_real_values_never_enter_logs(self):
        live = step("acceptance-live.yml", "acceptance-live", LIVE_STEP)
        self.assertEqual(
            live,
            {
                "name": LIVE_STEP,
                "env": {
                    "NCI_SIP_ACCEPTANCE_MODE": "live",
                    "NCI_SIP_ACCEPTANCE_ENVIRONMENT": "evs-only",
                    "NCI_SIP_EVS_LICENSE_KEY": "${{ secrets.NCI_SIP_EVS_LICENSE_KEY }}",
                    "CREDENTIAL_PLACEHOLDER": "NCI_SIP_CONFIGURE_ME",
                },
                "run": "unset NCI_SIP_CADSR_CREDENTIAL\n"
                'env -u LD_LIBRARY_PATH -u LD_PRELOAD "${pythonLocation}/bin/python" '
                '-c "import sys; assert sys.version_info >= (3, 14); '
                "print('Python starts without runner LD variables')\"\n"
                'absent=""\n'
                "for name in NCI_SIP_EVS_LICENSE_KEY; do\n"
                '  if [ -z "${!name}" ] || [ "${!name}" = "$CREDENTIAL_PLACEHOLDER" ]; then\n'
                '    absent="$absent $name"\n    unset "$name"\n  fi\ndone\n'
                'echo "- Credentials absent from the live run:${absent:- none}" '
                '| tee -a acceptance/network.md >> "$GITHUB_STEP_SUMMARY"\n'
                'status=0\nstarted="$(date +%s)"\n'
                "env -u Python_ROOT_DIR -u Python2_ROOT_DIR -u Python3_ROOT_DIR "
                "-u pythonLocation -u LD_LIBRARY_PATH -u LD_PRELOAD "
                "pdm run acceptance tests/test_evs.py tests/test_protocol.py -n 0 -rs "
                "--report=live.json || status=$?\n"
                "seconds=$(( $(date +%s) - started ))\n"
                'echo "- Serial EVS/protocol live suite: ${seconds} s, exit status ${status}." '
                '>> "$GITHUB_STEP_SUMMARY"\n'
                'if [ "$status" -gt 1 ] || [ ! -s acceptance/live.json ]; then\n'
                '  echo "::error title=The live run did not finish::'
                'exit status ${status}, or no report."\n'
                "  exit 1\nfi\n"
                "pdm run python -m nci_sip_acceptance.report acceptance/live.json "
                "--check-complete live\n",
            },
        )
        for supplied in (
            ("", ""),
            (module.PLACEHOLDER, module.PLACEHOLDER),
            ("PRIVATE-LIVE-EVS-CANARY", "PRIVATE-LIVE-CADSR-CANARY"),
            (module.PLACEHOLDER, "PRIVATE-LIVE-CADSR-CANARY"),
            ("PRIVATE-LIVE-EVS-CANARY", module.PLACEHOLDER),
        ):
            with self.subTest(supplied=supplied), TemporaryDirectory() as directory:
                self.assert_live_environment(Path(directory), live, supplied)
        arguments = shlex.split(suite_line("acceptance-live.yml", "acceptance-live", LIVE_STEP))
        self.assertEqual(
            arguments[: arguments.index("pdm")],
            [
                "env",
                "-u",
                "Python_ROOT_DIR",
                "-u",
                "Python2_ROOT_DIR",
                "-u",
                "Python3_ROOT_DIR",
                "-u",
                "pythonLocation",
                "-u",
                "LD_LIBRARY_PATH",
                "-u",
                "LD_PRELOAD",
            ],
        )

    def assert_live_environment(self, root, live, supplied):
        root.joinpath("acceptance").mkdir()
        executable = root / "pdm"
        executable.write_text(
            f"#!{sys.executable}\n"
            + """
import json, os, sys
from pathlib import Path
if sys.argv[1:3] == ["run", "acceptance"]:
    Path("seen.json").write_text(json.dumps({k:v for k,v in os.environ.items() if k in
        ("NCI_SIP_EVS_LICENSE_KEY", "NCI_SIP_CADSR_CREDENTIAL", "Python_ROOT_DIR",
         "Python2_ROOT_DIR", "Python3_ROOT_DIR", "pythonLocation",
         "LD_LIBRARY_PATH", "LD_PRELOAD")}))
    Path("acceptance/live.json").write_text("{}")
"""
        )
        executable.chmod(0o700)
        clock = root / "date"
        clock.write_text("#!/bin/sh\nprintf '1765263600\\n'\n")
        clock.chmod(0o700)
        environment = os.environ | {
            "PATH": str(root) + os.pathsep + os.environ["PATH"],
            "GITHUB_STEP_SUMMARY": str(root / "summary"),
            "CREDENTIAL_PLACEHOLDER": live["env"]["CREDENTIAL_PLACEHOLDER"],
            "NCI_SIP_EVS_LICENSE_KEY": supplied[0],
            "NCI_SIP_CADSR_CREDENTIAL": supplied[1],
            "Python_ROOT_DIR": "runner-context",
            "Python2_ROOT_DIR": "runner-context",
            "Python3_ROOT_DIR": "runner-context",
            "pythonLocation": str(Path(sys.executable).parent.parent),
            # Empty LD values exercise key removal without executing an injected library.
            "LD_LIBRARY_PATH": "",
            "LD_PRELOAD": "",
        }
        result = subprocess.run(  # noqa: S603 - repository step with an owned fake acceptance CLI.
            ["bash", "-c", live["run"]],  # noqa: S607
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        names = ("NCI_SIP_EVS_LICENSE_KEY",)
        expected = {
            name: value
            for name, value in zip(names, supplied[:1], strict=True)
            if value not in ("", module.PLACEHOLDER)
        }
        self.assertEqual(json.loads(root.joinpath("seen.json").read_text()), expected)
        summary = root.joinpath("summary").read_text()
        absent = "".join(f" {name}" for name in names if name not in expected) or " none"
        self.assertEqual(
            summary,
            f"- Credentials absent from the live run:{absent}\n"
            "- Serial EVS/protocol live suite: 0 s, exit status 0.\n",
        )
        self.assertNotIn("PRIVATE-LIVE-", result.stdout + result.stderr + summary)
        self.assertEqual(
            result.stdout,
            "Python starts without runner LD variables\n",
        )
        self.assertEqual(
            root.joinpath("acceptance/network.md").read_text(),
            f"- Credentials absent from the live run:{absent}\n",
        )

    def test_the_weekly_fixture_run_runs_the_same_gates_as_ci(self):
        self.assertEqual(
            fixture_env("ci.yml", "acceptance"),
            FIXTURE_ENV | {"PYTHONPATH": "${{ github.workspace }}"},
        )
        self.assertEqual(
            step("acceptance-live.yml", "acceptance-live", FIXTURE_STEP),
            {
                "name": FIXTURE_STEP,
                "env": FIXTURE_ENV,
                "run": "status=0\n"
                "pdm run acceptance tests/test_evs.py tests/test_protocol.py -n 4 "
                "--dist worksteal --report=fixture.json || status=$?\n"
                'if [ "$status" -gt 1 ] || [ ! -s acceptance/fixture.json ]; then\n'
                '  echo "::error title=The fixture run did not finish::'
                'exit status ${status}, or no report."\n'
                "  exit 1\nfi\n"
                "pdm run python -m nci_sip_acceptance.report acceptance/fixture.json "
                "--check-complete fixture\n",
            },
        )

    def test_no_secret_reaches_either_fixture_run(self):
        # The job's environment and the fixture step's environment, inputs, condition and
        # script: everything the fixture run can see.
        for workflow, job in (("ci.yml", "acceptance"), ("acceptance-live.yml", "acceptance-live")):
            with self.subTest(workflow=workflow):
                fixture = step(workflow, job, FIXTURE_STEP)
                visible = {
                    "job env": jobs(workflow)[job].get("env", {}),
                    **{key: fixture.get(key, "") for key in ("env", "with", "if", "run")},
                }
                leaking = [key for key, part in visible.items() if "secrets." in json.dumps(part)]
                self.assertEqual(leaking, [])

    def test_fixture_parallel_runs_steal_work_and_live_is_serial(self):
        # The default load distribution left one worker with the slow tail (#222).
        fixture = (
            "pdm run acceptance tests/test_evs.py tests/test_protocol.py -n 4 "
            "--dist worksteal --report=fixture.json || status=$?"
        )
        live = (
            "env -u Python_ROOT_DIR -u Python2_ROOT_DIR -u Python3_ROOT_DIR "
            "-u pythonLocation -u LD_LIBRARY_PATH -u LD_PRELOAD "
            "pdm run acceptance tests/test_evs.py tests/test_protocol.py -n 0 -rs "
            "--report=live.json || status=$?"
        )
        runs = {
            ("ci.yml", "acceptance", FIXTURE_STEP): (
                "pdm run acceptance -n auto --dist worksteal --report=fixture.json || status=$?"
            ),
            ("acceptance-live.yml", "acceptance-live", FIXTURE_STEP): fixture,
            ("acceptance-live.yml", "acceptance-live", LIVE_STEP): live,
        }
        for (workflow, job, name), expected in runs.items():
            with self.subTest(workflow=workflow, step=name):
                self.assertEqual(suite_line(workflow, job, name), expected)
