"""Advisory mutation targets and results are observable without affecting required CI."""

# ruff: noqa: E501 - exact workflow commands and event expressions are contracts.

import errno
import json
import os
import subprocess
import sys
import tomllib
import unittest
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.processes import wait_until
from scripts.validation.advisory_scope import git as run_git
from scripts.validation.mutation_advisory import (
    Workspace,
    changed_owners,
    collect,
    main,
    observation,
)

from fakes import workflow_yaml

ROOT = Path(__file__).resolve().parents[1]
EMPTY_STOCK_META = '{"exit_code_by_key": {}, "source_span_by_key": {}}'
UNIT_RATCHET_FILE = "tests/test_typing_conventions.py"
UNIT_RATCHET_METHOD = "test_each_package_matches_its_exact_recorded_escape_counts"
UNIT_RATCHET_NODE = f"{UNIT_RATCHET_FILE}::TypingConventionsTest::{UNIT_RATCHET_METHOD}"
UNIT_RATCHET_REASON = (
    "Stock Mutmut adds generated typing escapes; the ratchet measures clean repository source."
)
UNIT_SETTINGS_FILE = "tests/test_docs.py"
UNIT_SETTINGS_METHOD = "test_quickstart_introduces_exactly_the_settings_the_code_reads"
UNIT_SETTINGS_NODE = f"{UNIT_SETTINGS_FILE}::DocumentationTest::{UNIT_SETTINGS_METHOD}"
UNIT_SETTINGS_REASON = (
    "Stock Mutmut generates strings that look like new settings; "
    "the inventory measures clean repository source."
)
UNIT_WHEEL_FILE = "tests/test_traffic_identity_cli.py"
UNIT_WHEEL_METHOD = "test_installed_wheel_shows_and_generates_an_identity_without_network_use"
UNIT_WHEEL_NODE = f"{UNIT_WHEEL_FILE}::CoreIdentityWheelSmokeTest::{UNIT_WHEEL_METHOD}"
UNIT_WHEEL_REASON = (
    "Stock Mutmut's generated source imports mutmut, which the fresh environment "
    "of the installed wheel does not have; the smoke test measures the clean wheel."
)
UNIT_DESELECTIONS = {
    UNIT_WHEEL_NODE: UNIT_WHEEL_REASON,
    UNIT_SETTINGS_NODE: UNIT_SETTINGS_REASON,
    UNIT_RATCHET_NODE: UNIT_RATCHET_REASON,
}
UNIT_DESELECTIONS_TEXT = "\n".join(
    f"- `{node}`: {reason}" for node, reason in sorted(UNIT_DESELECTIONS.items())
)
UNIT_COLLECTION_UNAVAILABLE = (
    f"Configured unit deselections:\n\n{UNIT_DESELECTIONS_TEXT}\n\n"
    "Uncollected unit deselection IDs:\n\nUnavailable: full unit collection did not complete."
)

STATS_CHILD_FIXTURE = """\
import os
import subprocess
import sys
from pathlib import Path

from {module} import value


def test_value():
    if os.environ.get("MUTANT_UNDER_TEST") == "stats":
        receipt = Path(os.environ["GITHUB_STEP_SUMMARY"]).with_suffix(".stats-child")
        subprocess.run(
            [sys.executable, "-I", "-c",
             "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
             "import {module} as demo; "
             "assert Path(demo.__file__).resolve() == Path(sys.argv[1]) / '{module}.py'; "
             "assert demo.value() is False; Path(sys.argv[2]).write_text('{module}')",
             str(Path.cwd().resolve() / "src"), str(receipt)],
            check=True,
        )
    assert value() is False
"""


def expected_deselections():
    recheck = "Re-run the full self-test enumeration without -x after any Mutmut version change."
    furnished = "Stock Mutmut trampolines fail furnished-child source attestation."
    attribution = "Stock Mutmut changes the frame names used for diagnostic attribution."
    monitoring = "Stock Mutmut trampolines cannot emit the source-line monitoring events."
    groups = (
        (
            furnished,
            "test_native_controlled.py",
            (
                "test_native_serial_node_shares_controller_release_and_budget[None]",
                "test_native_serial_node_shares_controller_release_and_budget[3]",
                "test_native_publication_failure_keeps_an_incomplete_or_prior_report[final]",
                "test_native_cleanup_failure_keeps_the_passing_case_and_marks_the_run_failed",
                "test_native_ordinary_case_failure_is_a_completed_inspectable_run",
                "test_sessionfinish_failure_preserves_failed_report_after_passing_native_item",
                "test_native_handoff_refuses_before_operational_imports[furnished]",
            ),
        ),
        (
            attribution,
            "test_recorder_evidence.py",
            ("test_recorder_junit_distinguishes_refusals_without_private_data",),
        ),
        (
            attribution,
            "test_request_budget.py",
            ("test_reader_refused_at_its_first_read_records_the_identity_stage",),
        ),
        (
            attribution,
            "test_request_failure_capture.py",
            (
                "test_stale_refusal_persists_its_origin_and_keeps_admission_closed",
                "test_busy_refusal_names_the_observed_transaction_holder",
                "test_null_counter_reports_the_explicit_storage_refusal",
                "test_missing_lease_reports_the_explicit_storage_refusal",
                "test_null_heartbeat_reports_the_explicit_storage_refusal",
                "test_origin_keeps_a_caught_helper_location_without_self",
                "test_observer_failure_keeps_its_supervision_origin",
                "test_unreadable_clock_keeps_its_caught_origin",
            ),
        ),
        (
            monitoring,
            "test_request_supervision.py",
            (
                "test_competing_local_failure_keeps_first_completed_latch",
                "test_competing_failure_writes_the_detail_of_the_first_latched_cause",
            ),
        ),
        (
            attribution,
            "test_request_transport_bodies.py",
            (
                (
                    "test_expected_cleanup_preserves_policy_reason_and_retirement"
                    "[release-64-accounting-None-1-None]"
                ),
            ),
        ),
    )
    return {
        f"selftests/{file}::{name}": f"{reason} {recheck}"
        for reason, file, names in groups
        for name in names
    }


class AdvisoryWorkflowTest(unittest.TestCase):
    maxDiff = None

    def test_advisory_has_its_own_read_only_workflow_and_visible_artifacts(self):
        path = ROOT / ".github/workflows/mutation-monitor.yml"
        workflow = workflow_yaml(path.read_text())
        self.assertEqual(workflow["name"], "Mutation advisory")
        self.assertEqual(
            workflow[True],
            {
                "pull_request": None,
                "push": {"branches": ["main"]},
                "workflow_dispatch": {
                    "inputs": {
                        "base_sha": {
                            "description": "Full base commit for the advisory diff",
                            "required": True,
                            "type": "string",
                        }
                    }
                },
            },
        )
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(
            workflow["jobs"],
            {
                "advisory": {
                    "name": "Stock Mutmut advisory (${{ matrix.domain }})",
                    "runs-on": "ubuntu-24.04",
                    "timeout-minutes": "${{ github.event_name == 'workflow_dispatch' && matrix.domain == 'selftest' && 100 || 45 }}",
                    "strategy": {"fail-fast": False, "matrix": {"domain": ["unit", "selftest"]}},
                    "steps": [
                        {
                            "uses": "actions/checkout@PIN",
                            "with": {
                                "ref": "${{ github.event.pull_request.head.sha || github.sha }}",
                                "fetch-depth": 0,
                                "persist-credentials": False,
                            },
                        },
                        {
                            "uses": "$/.github/actions/setup",
                            "with": {"workflow-lint": "${{ matrix.domain == 'unit' }}"},
                        },
                        {
                            "name": "Run stock Mutmut on touched functions",
                            "env": {
                                "BASE_SHA": "${{ github.event.pull_request.base.sha || inputs.base_sha || github.event.before || 'HEAD^' }}",
                                "HEAD_SHA": "${{ github.event.pull_request.head.sha || github.sha }}",
                                "DOMAIN": "${{ matrix.domain }}",
                            },
                            "run": 'pdm run python -m scripts.validation.mutation_advisory --base "$BASE_SHA" --head "$HEAD_SHA" --domain "$DOMAIN" --evidence "$RUNNER_TEMP/mutation-advisory"',
                        },
                        {
                            "name": "Retain advisory observations and execution evidence",
                            "if": "always()",
                            "uses": "actions/upload-artifact@PIN",
                            "with": {
                                "name": "mutation-advisory-${{ github.event.pull_request.head.sha || github.sha }}-${{ matrix.domain }}",
                                "path": "${{ runner.temp }}/mutation-advisory",
                                "if-no-files-found": "warn",
                                "retention-days": 30,
                            },
                        },
                    ],
                }
            },
        )


class AdvisoryObservationTest(unittest.TestCase):
    def test_tool_failures_and_incomplete_evidence_keep_distinct_statuses(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        run_log = Path(directory.name) / "run.log"
        for run, results, log, expected in (
            (1, 0, "Failed to run clean test", "BASELINE_FAILED"),
            (1, 1, "failed to collect stats. runner returned 1", "BASELINE_FAILED"),
            (1, 0, "the selected tests do not cover any code", "INCOMPLETE"),
            (1, 0, "Filtered for specific mutants, but nothing matches", "INCOMPLETE"),
            (1, 0, "traceback", "RUNNER_FAILED"),
            (0, 1, "", "RUNNER_FAILED"),
        ):
            with self.subTest(expected=expected, log=log):
                run_log.write_text(log)
                self.assertEqual(
                    observation(run, results, run_log, incomplete=True, timed_out=False), expected
                )

    def test_deletion_inside_a_surviving_method_retains_its_owner(self):
        before = "class Box:\n    def width(self):\n        prepared()\n        return 2\n\ndef old():\n    return 1\n"
        after = "class Box:\n    def width(self):\n        return 2\n"
        self.assertEqual(changed_owners(before, after), {"Box.width"})


class AdvisoryCollectionTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        scratch = Path(directory.name)
        mirror = scratch / "mutants"
        (mirror / "src").mkdir(parents=True)
        self.work = Workspace(scratch, mirror, {})
        self.evidence = scratch / "evidence"
        self.evidence.mkdir()
        self.patterns = ["demo.x_value__mutmut_*"]

    def test_terminal_stock_group_does_not_hide_timeout_or_survivors(self):
        # A capped run still owes the caller its confirmed results and a reaped leader.
        survivor = "demo.x_value__mutmut_1"
        unchecked = "demo.x_value__mutmut_2"
        raw = json.dumps(
            {"exit_code_by_key": {survivor: 0, unchecked: None}, "source_span_by_key": {}}
        )
        (self.work.mirror / "src/demo.py.meta").write_text(raw)
        stock = self.work.project / "mutmut"
        stock.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = run ]; then\n'
            "    IFS= read -r release < stock-release\n"
            "    printf 'stock child exited\\n'\n"
            "else\n"
            f"    printf '%s\\n' '{survivor}: survived' '{unchecked}: not checked'\n"
            "fi\n"
        )
        stock.chmod(0o700)
        os.mkfifo(self.work.project / "stock-release")
        modes = ("injected", "native") if sys.platform == "darwin" else ("injected",)
        for mode in modes:
            with self.subTest(mode=mode):
                evidence = self.evidence / mode
                evidence.mkdir()
                report, pid = self.collect_with_terminal_stock_group(
                    evidence, inject=mode == "injected"
                )
                self.assertEqual(report["status"], "INCOMPLETE")
                self.assertEqual(report["timeouts"], {"run": 0})
                self.assertEqual(report["survivors"], [survivor])
                self.assertEqual(report["unchecked_keys"], [unchecked])
                self.assertEqual((evidence / "run.log").read_text(), "stock child exited\n")
                self.assertEqual((evidence / "raw/src/demo.py.meta").read_text(), raw)
                with self.assertRaises(ChildProcessError):
                    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)

    def collect_with_terminal_stock_group(self, evidence, *, inject):
        real_killpg = os.killpg
        release = os.open(self.work.project / "stock-release", os.O_RDWR | os.O_NONBLOCK)
        leaders = []

        def signal_group(group, signum):
            first = not leaders
            if first:
                leaders.append(group)
                os.write(release, b"exit\n")
                self.assertTrue(
                    wait_until(
                        lambda: (
                            os.waitid(os.P_PID, group, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                            is not None
                        ),
                        5,
                        interval=0.01,
                    ),
                    "owned child did not reach terminal state",
                )
            states = self.stock_group_states(group)
            # Independently census the group; an empty group must take the real ESRCH path.
            terminal = bool(states) and all(state.startswith("Z") for state in states)
            if first:
                self.assertTrue(terminal, (group, states))
            if inject and terminal:
                raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
            return real_killpg(group, signum)

        try:
            with (
                patch.object(sys, "executable", str(self.work.project / "python")),
                patch.object(os, "killpg", side_effect=signal_group),
            ):
                report = collect(
                    self.work, evidence, self.patterns, sources=["src/demo.py"], run_seconds=0
                )
        finally:
            os.close(release)
        return report, leaders[0]

    @staticmethod
    def stock_group_states(group):
        result = subprocess.run(
            ["/bin/ps", "-ax", "-o", "pgid=,state="],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return [
            state
            for pgid, state in map(str.split, result.stdout.splitlines())
            if int(pgid) == group
        ]

    def test_no_tests_does_not_hide_a_pytest_internal_error(self):
        error_key = "demo.x_value__mutmut_1"
        no_tests_key = "demo.x_value__mutmut_2"
        meta = {"exit_code_by_key": {error_key: 3, no_tests_key: 33}, "source_span_by_key": {}}
        (self.work.mirror / "src/demo.py.meta").write_text(json.dumps(meta))

        def stock(_mutmut, _project, _env, log, command, *_args, **_kwargs):
            log.write_text(
                f"    {error_key}: killed\n    {no_tests_key}: no tests\n"
                if command == "results"
                else ""
            )
            return 0

        with patch("scripts.validation.mutation_advisory.run_stock", side_effect=stock):
            report = collect(self.work, self.evidence, self.patterns, sources=["src/demo.py"])
        self.assertEqual(
            report,
            {
                "status": "RUNNER_FAILED",
                "incomplete": True,
                "pytest_internal_errors": [error_key],
                "timeouts": {},
                "stock_counts": {"killed": 1, "no tests": 1},
                "survivors": [],
                "unchecked_keys": [no_tests_key],
                "zero_key_patterns": [],
            },
        )

    def test_timeout_preserves_reports_without_counting_a_truncated_result(self):
        meta = {
            "exit_code_by_key": {"demo.x_value__mutmut_1": 0, "demo.x_value__mutmut_2": 1},
            "source_span_by_key": {},
        }
        meta_text = json.dumps(meta)
        (self.work.mirror / "src/demo.py.meta").write_text(meta_text)
        partial = "    demo.x_value__mutmut_1: survived\n"
        for phase, seconds in (("run", 2100), ("results", 30)):
            with self.subTest(phase=phase), TemporaryDirectory(dir=self.evidence) as directory:
                evidence = Path(directory)
                result_line = (
                    "    demo.x_value__mutmut_2: killed\n"
                    if phase == "run"
                    else "    demo.x_value__mutmut_2: kil"
                )

                def stock(
                    _mutmut,
                    _project,
                    _env,
                    log,
                    command,
                    *_args,
                    result_line=result_line,
                    phase=phase,
                    **_kwargs,
                ):
                    log.write_text(
                        partial + result_line if command == "results" else "Ran some tests\n"
                    )
                    if command == phase:
                        return None
                    return 0

                with patch("scripts.validation.mutation_advisory.run_stock", side_effect=stock):
                    report = collect(self.work, evidence, self.patterns, sources=["src/demo.py"])
                self.assertEqual(
                    report,
                    {
                        "status": "INCOMPLETE",
                        "incomplete": True,
                        "pytest_internal_errors": [],
                        "timeouts": {phase: seconds},
                        "stock_counts": {"survived": 1, "killed": 1}
                        if phase == "run"
                        else {"survived": 1},
                        "survivors": ["demo.x_value__mutmut_1"],
                        "unchecked_keys": [] if phase == "run" else ["demo.x_value__mutmut_2"],
                    },
                )
                self.assertEqual((evidence / "results.txt").read_text(), partial + result_line)
                self.assertEqual((evidence / "raw/src/demo.py.meta").read_text(), meta_text)

    def test_interruption_preserves_a_partial_metadata_file_byte_for_byte(self):
        partial = b'{"exit_code_by_key":'
        (self.work.mirror / "src/demo.py.meta").write_bytes(partial)

        def stock(_mutmut, _project, _env, log, command, *_args, **_kwargs):
            if command == "run":
                return None
            log.write_text("")
            return 1

        with patch("scripts.validation.mutation_advisory.run_stock", side_effect=stock):
            collect(self.work, self.evidence, self.patterns, sources=["src/demo.py"])
        self.assertEqual((self.evidence / "raw/src/demo.py.meta").read_bytes(), partial)


def git(root, *args):
    return run_git(root, *args).strip()


class AdvisoryCommandTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        git(self.root, "init", "-q")
        git(self.root, "config", "user.name", "Advisory fixture")
        git(self.root, "config", "user.email", "advisory-fixture@example.invalid")
        self.write("pyproject.toml", "[tool.pytest.ini_options]\n")
        self.write("acceptance/pyproject.toml", "[tool.pytest.ini_options]\n")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        git(self.root, "add", ".")
        git(self.root, "-c", "commit.gpgsign=false", "commit", "-qm", "commit fixture")
        return git(self.root, "rev-parse", "HEAD")

    @staticmethod
    def advisory_arguments(domain, base, head, evidence):
        return ["--base", base, "--head", head, "--domain", domain, "--evidence", str(evidence)]

    def advisory(self, domain, base, head, evidence):
        return subprocess.run(  # noqa: S603 - fixed in-repository test command and generated fixture refs
            [
                sys.executable,
                "-m",
                "scripts.validation.mutation_advisory",
                *self.advisory_arguments(domain, base, head, evidence),
            ],
            cwd=self.root,
            env=os.environ
            | {
                "PYTHONPATH": str(ROOT),
                "GITHUB_STEP_SUMMARY": str(evidence.with_suffix(".md")),
                # Exercise a canonical scratch path even on macOS, where the system
                # temporary directory is normally reached through a symlink.
                "TMPDIR": str(self.root.resolve().parent),
            },
            text=True,
            capture_output=True,
            timeout=40,
            check=False,
        )

    def invoke_with_fixture(self, base, head, evidence, *, domain="unit"):
        step_summary = evidence.with_suffix(".md")
        argv = ["mutation_advisory", *self.advisory_arguments(domain, base, head, evidence)]
        with (
            chdir(self.root),
            patch.object(sys, "argv", argv),
            patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(step_summary)),
            patch("scripts.validation.mutation_advisory.exit_on_sigterm"),
            redirect_stdout(StringIO()) as stdout,
        ):
            exit_code = main()
        return exit_code, stdout.getvalue(), step_summary

    def accounting_scope(self):
        for module in ("demo", "extra"):
            self.write(f"src/{module}.py", "def value():\n    return True\n")
        base = self.commit()
        for module in ("demo", "extra"):
            self.write(f"src/{module}.py", "def value():\n    return False\n")
        return base, self.commit()

    def accounting_report(self, base, head, evidence, rows, extra_meta):
        keys = {"demo.x_value__mutmut_1": 0, "demo.x_value__mutmut_2": 1}
        demo_meta = json.dumps(
            {
                "exit_code_by_key": keys,
                "source_span_by_key": {key: [2, 11, 2, 16] for key in keys},
            }
        )

        def stock(_mutmut, project, _env, log, command, *_args, **_kwargs):
            if command == "run":
                config = tomllib.loads((project / "pyproject.toml").read_text())
                source = project / config["tool"]["mutmut"]["mutants_dir"] / "src"
                (source / "demo.py.meta").write_text(demo_meta)
                if extra_meta is not None:
                    (source / "extra.py.meta").write_text(extra_meta)
            log.write_text(rows if command == "results" else "")
            return 0

        with patch("scripts.validation.mutation_advisory.run_stock", side_effect=stock):
            exit_code, stdout, _ = self.invoke_with_fixture(base, head, evidence)
        self.assertEqual(exit_code, 0, stdout)
        return json.loads((evidence / "summary.json").read_text()), stdout

    def test_complete_report_distinguishes_a_verified_zero_key_pattern(self):
        base, head = self.accounting_scope()
        report, stdout = self.accounting_report(
            base,
            head,
            self.root / "complete",
            "    demo.x_value__mutmut_1: survived\n    demo.x_value__mutmut_2: killed\n",
            EMPTY_STOCK_META,
        )
        self.assertEqual(report["status"], "COMPLETE")
        self.assertIs(report["incomplete"], False)
        self.assertEqual(report["zero_key_patterns"], ["extra.x_value__mutmut_*"])
        self.assertEqual(report["stock_counts"], {"survived": 1, "killed": 1})
        self.assertIn(
            "Patterns with zero generated keys: ['extra.x_value__mutmut_*']", stdout.splitlines()
        )

    def test_zero_key_accounting_never_excuses_missing_verdicts_or_unverified_inventory(self):
        base, head = self.accounting_scope()
        first_row = "    demo.x_value__mutmut_1: survived\n"
        full_rows = first_row + "    demo.x_value__mutmut_2: killed\n"
        for label, rows, meta, zero_keys in (
            ("missing verdict", first_row, EMPTY_STOCK_META, ["extra.x_value__mutmut_*"]),
            (
                "nonterminal verdict",
                first_row + "    demo.x_value__mutmut_2: not checked\n",
                EMPTY_STOCK_META,
                ["extra.x_value__mutmut_*"],
            ),
            ("missing selected file", full_rows, None, None),
            ("torn metadata", full_rows, '{"exit_code_by_key":', None),
            (
                "invalid exit map",
                full_rows,
                '{"exit_code_by_key": [], "source_span_by_key": {}}',
                None,
            ),
            (
                "partial inventory",
                full_rows,
                '{"exit_code_by_key": {}, "source_span_by_key": {"extra.x_value__mutmut_1": [2, 11, 2, 16]}}',
                None,
            ),
            (
                "truncated export",
                full_rows + "    extra.x_value__mutmut_1: kil",
                EMPTY_STOCK_META,
                None,
            ),
            (
                "result not in inventory",
                full_rows + "    extra.x_value__mutmut_1: killed\n",
                EMPTY_STOCK_META,
                None,
            ),
        ):
            with self.subTest(case=label):
                report, _ = self.accounting_report(base, head, self.root / label, rows, meta)
                self.assertEqual(report["status"], "INCOMPLETE")
                self.assertIs(report["incomplete"], True)
                self.assertEqual(report.get("zero_key_patterns"), zero_keys)

    def test_only_manual_selftests_get_the_extended_stock_run_timeout(self):
        for path in ("src/demo.py", "acceptance/src/demo.py"):
            self.write(path, "def value():\n    return True\n")
        base = self.commit()
        for path in ("src/demo.py", "acceptance/src/demo.py"):
            self.write(path, "def value():\n    return False\n")
        head = self.commit()
        for event, domain, seconds in (
            ("workflow_dispatch", "selftest", 5400),
            ("workflow_dispatch", "unit", 2100),
            ("pull_request", "selftest", 2100),
            ("pull_request", "unit", 2100),
            ("push", "selftest", 2100),
            ("push", "unit", 2100),
        ):
            with self.subTest(event=event, domain=domain):
                self.assert_stock_timeouts(base, head, event, domain, seconds)

    def assert_stock_timeouts(self, base, head, event, domain, seconds):
        evidence = self.root / "reports" / event / domain

        def capped(_mutmut, _project, _env, log, *_args, timeout) -> None:
            log.write_text(f"{timeout}\n")

        with (
            patch.dict(os.environ, GITHUB_EVENT_NAME=event),
            patch("scripts.validation.mutation_advisory.run_stock", side_effect=capped),
        ):
            exit_code, _, _ = self.invoke_with_fixture(base, head, evidence, domain=domain)
        self.assertEqual(exit_code, 0)
        report = json.loads((evidence / "summary.json").read_text())
        self.assertEqual(report["timeouts"], {"run": seconds, "results": 30})
        self.assertEqual(report["stock_run_limit_seconds"], seconds)
        self.assertEqual((evidence / "run.log").read_text(), f"{seconds}\n")
        self.assertEqual((evidence / "results.txt").read_text(), "30\n")

    def test_documentation_change_reports_no_scope_without_running_mutmut(self):
        base = self.commit()
        self.write("README.md", "An adapter\n")
        head = self.commit()
        evidence = self.root / "advisory"
        result = self.advisory("unit", base, head, evidence)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::Mutation advisory (unit): NO_SCOPE", result.stdout.splitlines())
        self.assertEqual(
            evidence.with_suffix(".md").read_text(),
            "## Mutation advisory (unit): NO_SCOPE\n\n"
            "See the retained advisory artifact for scope, stock results and raw exits.\n",
        )
        report = json.loads((evidence / "summary.json").read_text())
        self.assertEqual(
            (report["base"], report["head"], report["status"], report["targets"]),
            (base, head, "NO_SCOPE", {}),
        )
        self.assertEqual({path.name for path in evidence.iterdir()}, {"summary.json"})

    def test_failure_and_interruption_summaries_only_show_known_evidence(self):
        self.write("src/demo.py", "def value():\n    return True\n")
        base = self.commit()
        self.write("src/demo.py", "def value():\n    return False\n")
        head = self.commit()
        partial = b'{"exit_code_by_key":'
        for error, status, details, expected_exit in (
            (
                FileNotFoundError("mutmut executable missing"),
                "RUNNER_FAILED",
                "Reason: mutmut executable missing",
                1,
            ),
            (
                KeyboardInterrupt(),
                "INCOMPLETE",
                "Reason: interrupted\n\nIncomplete evidence: True",
                0,
            ),
        ):
            with self.subTest(status=status):
                evidence = self.root / status

                def stock(_mutmut, project, _env, _log, *_args, error=error, **_kwargs):
                    if isinstance(error, KeyboardInterrupt):
                        config = tomllib.loads((project / "pyproject.toml").read_text())
                        mirror = project / config["tool"]["mutmut"]["mutants_dir"]
                        (mirror / "src/demo.py.meta").write_bytes(partial)
                    raise error

                with patch("scripts.validation.mutation_advisory.run_stock", side_effect=stock):
                    exit_code, stdout, step_summary = self.invoke_with_fixture(base, head, evidence)
                self.assertEqual(exit_code, expected_exit)
                summary = f"Mutation advisory (unit): {status}\n\n{details}\n\n{UNIT_COLLECTION_UNAVAILABLE}"
                expected_stdout = [summary]
                if expected_exit == 0:
                    expected_stdout.append(f"::warning::Mutation advisory (unit): {status}")
                self.assertEqual(stdout.strip(), "\n".join(expected_stdout))
                self.assertEqual(
                    step_summary.read_text(),
                    f"## {summary}\n\nSee the retained advisory artifact for scope, stock results and raw exits.\n",
                )
                if isinstance(error, KeyboardInterrupt):
                    self.assertEqual((evidence / "raw/src/demo.py.meta").read_bytes(), partial)

    def test_completed_and_failed_stock_observations_are_warning_only(self):
        self.write("src/demo.py", "def value():\n    return True\n")
        base = self.commit()
        self.write("src/demo.py", "def value():\n    return False\n")
        head = self.commit()
        for status, incomplete, counts in (
            ("COMPLETE", False, {"survived": 1}),
            ("BASELINE_FAILED", True, {"not checked": 1}),
            ("RUNNER_FAILED", True, {"not checked": 1}),
        ):
            with self.subTest(status=status):
                evidence = self.root / status
                collection = {
                    "status": status,
                    "incomplete": incomplete,
                    "stock_counts": counts,
                    "timeouts": {},
                    "pytest_internal_errors": [],
                }
                with patch("scripts.validation.mutation_advisory.collect", return_value=collection):
                    exit_code, stdout, step_summary = self.invoke_with_fixture(base, head, evidence)
                self.assertEqual(exit_code, 0)
                self.assertIn(f"::warning::Mutation advisory (unit): {status}", stdout.splitlines())
                self.assertEqual(
                    step_summary.read_text(),
                    f"## Mutation advisory (unit): {status}\n\n"
                    f"Incomplete evidence: {incomplete}\n\nCommand timeouts (seconds): {{}}\n\n"
                    f"Pytest internal error keys: []\n\nStock outcome counts: {counts}\n\n"
                    f"{UNIT_COLLECTION_UNAVAILABLE}\n\n"
                    "See the retained advisory artifact for scope, stock results and raw exits.\n",
                )
                report = json.loads((evidence / "summary.json").read_text())
                self.assertEqual((report["status"], report["stock_counts"]), (status, counts))

    def test_cannot_succeed_without_a_recognized_written_report(self):
        head = self.commit()
        for case, content in (
            ("missing", None),
            ("unparsable", '{"status":'),
            ("unknown-status", '{"status":"UNRECOGNIZED"}'),
        ):
            with self.subTest(case=case):
                evidence = self.root / case

                def write_report(path, _report, content=content):
                    if content is not None:
                        path.write_text(content)

                with patch(
                    "scripts.validation.mutation_advisory.write_json", side_effect=write_report
                ):
                    exit_code, stdout, step_summary = self.invoke_with_fixture(head, head, evidence)
                self.assertEqual(exit_code, 1)
                self.assertEqual(stdout, "")
                self.assertFalse(step_summary.exists())

    def test_stock_runs_touched_functions_with_their_own_suite(self):
        for name in ("src/core_demo.py", "acceptance/src/acceptance_demo.py"):
            self.write(name, "def value():\n    return True\n\ndef other():\n    return True\n")
        self.write(
            "tests/test_demo.py",
            STATS_CHILD_FIXTURE.format(module="core_demo"),
        )
        self.write(
            "acceptance/selftests/test_demo.py",
            STATS_CHILD_FIXTURE.format(module="acceptance_demo"),
        )
        base = self.commit()
        for name in ("src/core_demo.py", "acceptance/src/acceptance_demo.py"):
            self.write(name, "def value():\n    return False\n\ndef other():\n    return True\n")
        head = self.commit()
        for domain, module in (("unit", "core_demo"), ("selftest", "acceptance_demo")):
            with self.subTest(domain=domain):
                evidence = self.root / domain
                result = self.advisory(domain, base, head, evidence)
                log = (evidence / "run.log").read_text() if (evidence / "run.log").exists() else ""
                self.assertEqual(result.returncode, 0, f"{result.stderr}\n{result.stdout}\n{log}")
                report = json.loads((evidence / "summary.json").read_text())
                self.assertEqual(report["targets"], {f"src/{module}.py": ["value"]})
                self.assertEqual(report["status"], "COMPLETE", log)
                self.assertEqual(evidence.with_suffix(".stats-child").read_text(), module)
                self.assertEqual(report["stock_counts"], {"killed": 1})
                self.assertEqual(
                    {line.strip() for line in (evidence / "results.txt").read_text().splitlines()},
                    {
                        f"{module}.x_value__mutmut_1: killed",
                        f"{module}.x_other__mutmut_1: not checked",
                    },
                )

    def test_test_only_diff_checks_functions_executed_by_changed_tests_in_each_domain(self):
        cases = (
            ("unit", "", "tests", "core_demo"),
            ("selftest", "acceptance/", "selftests", "acceptance_demo"),
        )
        self.add_changed_test_fixtures(cases, "assert not value()")
        base = self.commit()
        self.add_changed_test_fixtures(cases, "assert value() is False")
        head = self.commit()
        for domain, _, suite, module in cases:
            with self.subTest(domain=domain):
                evidence = self.root / domain
                result = self.advisory(domain, base, head, evidence)
                self.assertEqual(result.returncode, 0, f"{result.stderr}\n{result.stdout}")
                report = json.loads((evidence / "summary.json").read_text())
                self.assertEqual(report["targets"], {f"src/{module}.py": ["value"]})
                self.assertEqual(report["tests"], [f"{suite}/test_demo.py::test_value"])
                self.assertEqual(report["status"], "COMPLETE", report)
                self.assertEqual(report["stock_counts"], {"killed": 1})

    def test_changed_tests_select_attributed_parent_and_child_execution_only(self):
        bodies = ("collection_only", "from_parent", "from_child", "unattributed_child")
        self.write("src/demo.py", "\n".join(f"def {name}():\n    return True\n" for name in bodies))
        suite = "tests/test_scope.py"
        test = """\
import os
import subprocess
import sys

from demo import collection_only, from_parent

collection_only()


def test_changed():
    assert @ASSERTION@
    subprocess.run([sys.executable, '-c', 'from demo import from_child; assert from_child()'], check=True)
    env = {key: value for key, value in os.environ.items()
           if key == 'PYTHONPATH' or key.startswith('COVERAGE_')}
    subprocess.run([sys.executable, '-c', 'from demo import unattributed_child; assert unattributed_child()'],
                   check=True, env=env)
"""
        self.write(suite, test.replace("@ASSERTION@", "from_parent()"))
        base = self.commit()
        self.write(suite, test.replace("@ASSERTION@", "from_parent() is True"))
        head = self.commit()
        evidence = self.root / "advisory"

        def stock(_mutmut, _project, _env, log, *_args, **_kwargs):
            log.write_text("")
            return 0

        with patch("scripts.validation.mutation_advisory.run_stock", side_effect=stock):
            code, stdout, _ = self.invoke_with_fixture(base, head, evidence)

        self.assertEqual(code, 0, stdout)
        report = json.loads((evidence / "summary.json").read_text())
        self.assertEqual(report["tests"], [f"{suite}::test_changed"])
        self.assertEqual(report["targets"], {"src/demo.py": ["from_child", "from_parent"]})
        self.assertEqual(
            report["unattributed_coverage"],
            {"src/demo.py": ["collection_only", "unattributed_child"]},
        )

    def test_failing_changed_test_has_no_mutant_verdict(self):
        cases = (("unit", "", "tests", "core_demo"),)
        self.add_changed_test_fixtures(cases, "assert value() is False")
        base = self.commit()
        self.add_changed_test_fixtures(cases, "assert value() is True")
        head = self.commit()
        evidence = self.root / "advisory"

        result = self.advisory("unit", base, head, evidence)

        self.assertEqual(result.returncode, 0, f"{result.stderr}\n{result.stdout}")
        report = json.loads((evidence / "summary.json").read_text())
        self.assertEqual(report["status"], "BASELINE_FAILED")
        self.assertEqual(report["tests"], ["tests/test_demo.py::test_value"])
        self.assertEqual(report["targets"], {})
        self.assertFalse((evidence / "results.txt").exists())

    def add_changed_test_fixtures(self, cases, assertion):
        for _, package, suite, module in cases:
            self.write(
                f"{package}src/{module}.py",
                "def value():\n    return False\n\ndef other():\n    return True\n",
            )
            self.write(
                f"{package}{suite}/test_demo.py",
                f"from {module} import other, value\n\n"
                f"def test_value():\n    {assertion}\n\n"
                "def test_other():\n    assert other() is True\n",
            )

    def test_import_only_and_removed_tests_do_not_widen_scope(self):
        # A default may execute on an inline body line without calling that body.
        # Keep import-only defaults out of the selected file: stock trampolines can change them.
        self.write(
            "src/imported_only.py",
            "def unused(): return True\n\n"
            "def unused_multiline(\n"
            "    value=int('0')): raise AssertionError('body ran')\n",
        )
        self.write(
            "src/demo.py",
            "def used_multiline(\n    value: bool,\n) -> bool:\n    return not value\n",
        )
        self.write("tests/test_removed.py", "def test_removed():\n    assert True\n")
        base = self.commit()
        (self.root / "tests/test_removed.py").unlink()
        rows = []
        for case, call, targets in (
            ("import-only", "", {}),
            (
                "called-body",
                "    assert used_multiline(False) is True\n",
                {"src/demo.py": ["used_multiline"]},
            ),
        ):
            self.write(
                "tests/test_demo.py",
                "from demo import used_multiline\n"
                "from imported_only import unused, unused_multiline\n\n"
                "def test_import():\n"
                "    assert unused.__name__ == 'unused'\n"
                "    assert unused_multiline.__defaults__ == (0,)\n" + call,
            )
            rows.append((case, self.commit(), targets))

        for case, head, targets in rows:
            with self.subTest(case=case):
                evidence = self.root / case
                result = self.advisory("unit", base, head, evidence)
                self.assertEqual(result.returncode, 0, f"{result.stderr}\n{result.stdout}")
                report = json.loads((evidence / "summary.json").read_text())
                self.assertEqual(report["targets"], targets)
                self.assertEqual(report["tests"], ["tests/test_demo.py::test_import"])
                self.assertEqual(set(report["omissions"]), {"tests/test_removed.py"})
                self.assertEqual(report["status"], "INCOMPLETE")
                self.assertEqual((evidence / "results.txt").exists(), bool(targets))

    def test_changed_test_coverage_timeout_keeps_no_mutant_verdict(self):
        cases = (("unit", "", "tests", "core_demo"),)
        self.add_changed_test_fixtures(cases, "assert not value()")
        base = self.commit()
        self.add_changed_test_fixtures(cases, "assert value() is False")
        head = self.commit()
        evidence = self.root / "advisory"
        with patch("scripts.validation.mutation_advisory.program", return_value=None):
            exit_code, _, _ = self.invoke_with_fixture(base, head, evidence)

        self.assertEqual(exit_code, 0)
        report = json.loads((evidence / "summary.json").read_text())
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertIs(report["incomplete"], True)
        self.assertEqual(report["timeouts"], {"test_coverage": 600})
        self.assertEqual(report["tests"], ["tests/test_demo.py::test_value"])
        self.assertEqual(report["targets"], {})
        self.assertNotIn("survivors", report)
        self.assertFalse((evidence / "results.txt").exists())

    def test_test_only_coverage_time_reduces_the_stock_timeout(self):
        cases = (("selftest", "acceptance/", "selftests", "acceptance_demo"),)
        self.add_changed_test_fixtures(cases, "assert not value()")
        base = self.commit()
        self.add_changed_test_fixtures(cases, "assert value() is False")
        head = self.commit()
        targets = {"src/acceptance_demo.py": ["value"]}

        def stock(_mutmut, _project, _env, log, command, *_args, timeout):
            if command == "run":
                log.write_text(f"{timeout}\n")
                return None
            log.write_text("")
            return 0

        for label, event, elapsed, charged, remaining in (
            ("ordinary", "pull_request", 263.25, 264, 1836),
            ("extended", "workflow_dispatch", 263.25, 264, 5136),
            ("exhausted", "pull_request", 2100, 2100, 0),
        ):
            with (
                self.subTest(case=label),
                patch.dict(os.environ, GITHUB_EVENT_NAME=event),
                patch("scripts.validation.mutation_advisory.program", return_value=0),
                patch(
                    "scripts.validation.mutation_advisory.covered_functions", return_value=targets
                ),
                patch("scripts.validation.mutation_advisory.run_stock", side_effect=stock),
                patch(
                    "scripts.validation.mutation_advisory.monotonic",
                    side_effect=(1000, 1000 + elapsed),
                ),
            ):
                evidence = self.root / label
                exit_code, _, _ = self.invoke_with_fixture(base, head, evidence, domain="selftest")
                self.assertEqual(exit_code, 0)
                report = json.loads((evidence / "summary.json").read_text())
                self.assertEqual(report["status"], "INCOMPLETE")
                self.assertEqual(report["targets"], targets)
                self.assertEqual(report["test_coverage_elapsed_seconds"], charged)
                self.assertEqual(report["stock_run_limit_seconds"], remaining)
                if remaining:
                    self.assertEqual(report["timeouts"], {"run": remaining})
                    self.assertEqual((evidence / "run.log").read_text(), f"{remaining}\n")
                else:
                    self.assertEqual(report["reason"], "coverage used the run budget")
                    self.assertFalse((evidence / "results.txt").exists())

    def test_scoped_run_reports_the_exact_deselected_parameter_case(self):
        suite = "selftests/test_native_controlled.py"
        name = "test_native_serial_node_shares_controller_release_and_budget"
        template = (
            "import pytest\nfrom demo import value\n\n"
            "@pytest.mark.parametrize('worker', [None, 7])\n"
            f"def {name}(worker):\n"
            "    assert {assertion}\n"
        )
        self.write("acceptance/src/demo.py", "def value():\n    return False\n")
        self.write(f"acceptance/{suite}", template.format(assertion="not value()"))
        base = self.commit()
        self.write(f"acceptance/{suite}", template.format(assertion="value() is False"))
        head = self.commit()
        evidence = self.root / "advisory"

        result = self.advisory("selftest", base, head, evidence)

        self.assertEqual(result.returncode, 0, f"{result.stderr}\n{result.stdout}")
        report = json.loads((evidence / "summary.json").read_text())
        node = f"{suite}::{name}[None]"
        self.assertEqual(report["omissions"], {node: expected_deselections()[node]})
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertIs(report["incomplete"], True)
        self.assertEqual(report["stock_counts"], {"killed": 1})

    def test_unit_advisory_deselects_only_exact_nodes_and_reports_collection(self):
        # A replay can prepend the snapshot's validation directory before PYTHONPATH.
        self.write(
            "pyproject.toml", '[tool.pytest.ini_options]\npythonpath = ["snapshot-plugins"]\n'
        )
        self.write(
            "snapshot-plugins/mutation_advisory.py", '"""Older runner with no unit plugin."""\n'
        )
        source = (
            "def value():\n    return True\n\n"
            "def other():\n    return True\n\n"
            "def wheel():\n    return True\n"
        )
        self.write("src/core_demo.py", source)
        base = self.commit()
        self.write("src/core_demo.py", source.replace("True", "False"))
        deselected = (
            (UNIT_RATCHET_FILE, "TypingConventionsTest", UNIT_RATCHET_METHOD, "value"),
            (UNIT_SETTINGS_FILE, "DocumentationTest", UNIT_SETTINGS_METHOD, "other"),
            (UNIT_WHEEL_FILE, "CoreIdentityWheelSmokeTest", UNIT_WHEEL_METHOD, "wheel"),
        )
        for case, present in (("present", True), ("absent", False)):
            with self.subTest(case=case):
                for file, owner, method, function in deselected:
                    exact_test = (
                        f"    def {method}(self):\n"
                        "        self.fail('deselected test ran in the generated snapshot')\n\n"
                        if present
                        else ""
                    )
                    self.write(
                        file,
                        f"import unittest\nfrom core_demo import {function}\n\n"
                        f"class {owner}(unittest.TestCase):\n{exact_test}"
                        f"    def {method}_neighbor(self):\n"
                        f"        self.assertIs({function}(), False)\n",
                    )
                head = self.commit()
                evidence = self.root / case
                result = self.advisory("unit", base, head, evidence)
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads((evidence / "summary.json").read_text())
                log = (evidence / "run.log").read_text()
                self.assertEqual(report["status"], "COMPLETE", log)
                self.assertEqual(report["stock_counts"], {"killed": 3})
                self.assertEqual(report.get("unit_deselection_reasons"), UNIT_DESELECTIONS)
                uncollected = [] if present else sorted(UNIT_DESELECTIONS)
                self.assertEqual(report["uncollected_unit_deselections"], uncollected)
                self.assertIn(
                    f"Configured unit deselections:\n\n{UNIT_DESELECTIONS_TEXT}\n\n"
                    "Uncollected unit deselection IDs:\n\n"
                    + ("\n".join(f"- `{node}`" for node in uncollected) or "None.")
                    + "\n\n",
                    evidence.with_suffix(".md").read_text(),
                )

    def test_selftest_advisory_deselects_only_exact_nodes_and_reports_uncollected_ids(self):
        module = "acceptance/src/acceptance_demo.py"
        self.write(module, "def value():\n    return True\n")
        base = self.commit()
        self.write(module, "def value():\n    return False\n")
        file = "selftests/test_native_controlled.py"
        name = "test_native_cleanup_failure_keeps_the_passing_case_and_marks_the_run_failed"
        self.write(
            f"acceptance/{file}",
            "from acceptance_demo import value\n\n"
            f"def {name}():\n    assert False, 'incompatible exact node ran'\n\n"
            f"def {name}_neighbor():\n    assert value() is False\n",
        )
        head = self.commit()
        evidence = self.root / "selftest"
        result = self.advisory("selftest", base, head, evidence)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((evidence / "summary.json").read_text())
        self.assertEqual(report["status"], "COMPLETE")
        self.assertEqual(report["stock_counts"], {"killed": 1})
        expected = expected_deselections()
        uncollected = sorted(expected.keys() - {f"{file}::{name}"})
        self.assertEqual(report["selftest_deselection_reasons"], expected)
        self.assertEqual(report["uncollected_selftest_deselections"], uncollected)
        summary = evidence.with_suffix(".md").read_text().splitlines()
        start = summary.index("Configured self-test deselections:")
        end = summary.index(
            "See the retained advisory artifact for scope, stock results and raw exits."
        )
        self.assertEqual(
            summary[start:end],
            ["Configured self-test deselections:", ""]
            + [f"- `{node}`: {reason}" for node, reason in sorted(expected.items())]
            + ["", "Uncollected self-test deselection IDs:", ""]
            + [f"- `{node}`" for node in uncollected]
            + [""],
        )

    def test_selftest_advisory_does_not_report_missing_ids_after_a_collection_error(self):
        module = "acceptance/src/acceptance_demo.py"
        self.write(module, "def value():\n    return True\n")
        base = self.commit()
        self.write(module, "def value():\n    return False\n")
        self.write(
            "acceptance/selftests/test_broken.py", 'raise RuntimeError("owned collection error")\n'
        )
        head = self.commit()
        evidence = self.root / "selftest"
        result = self.advisory("selftest", base, head, evidence)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((evidence / "summary.json").read_text())
        self.assertEqual(report["status"], "BASELINE_FAILED")
        self.assertIsNone(report["uncollected_selftest_deselections"])
        summary = evidence.with_suffix(".md").read_text().splitlines()
        start = summary.index("Uncollected self-test deselection IDs:")
        self.assertEqual(
            summary[start:],
            [
                "Uncollected self-test deselection IDs:",
                "",
                "Unavailable: full self-test collection did not complete.",
                "",
                "See the retained advisory artifact for scope, stock results and raw exits.",
            ],
        )
