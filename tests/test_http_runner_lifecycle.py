"""The HTTP acceptance gate cannot reuse stale evidence or leave an owned child alive."""

import io
import json
import os
import select
import shlex
import signal
import socket
import subprocess
import sys
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts import acceptance_http as runner

SIGNAL_TEST_SECONDS = 10
EXPIRED_WAIT = b"wait slice expired\n"
MASKED_WAIT = b"masked\n"
PENDING_TERM = b"pending TERM\n"
HELD_SUITE = """\
import socket

with socket.socket(fileno=0) as hold:
    while hold.recv(1):
        hold.sendall(b'!')
"""


def _defer_term_in_wait(
    wait: Callable[[float | None], int], *, after_expiry: bool
) -> Callable[[float | None], int]:
    deferred = False

    def wait_with_deferred_term(timeout: float | None = None) -> int:
        nonlocal after_expiry, deferred
        if deferred:
            return wait(timeout)
        if after_expiry:
            try:
                return wait(timeout)
            except subprocess.TimeoutExpired:
                after_expiry = False
                os.write(sys.stdout.fileno(), EXPIRED_WAIT)
                raise
        deferred = True
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
        try:
            os.write(sys.stdout.fileno(), MASKED_WAIT)
            if sys.stdin.buffer.read(1) != b"r" or signal.SIGTERM not in signal.sigpending():
                raise RuntimeError("The parent did not leave SIGTERM pending before the wait")
            os.write(sys.stdout.fileno(), PENDING_TERM)
            # Model delayed dispatch across the real wait without requiring a native wait backend.
            return wait(timeout)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    return wait_with_deferred_term


def _drive_deferred_term(report: Path, held_fd: int, *, after_expiry: bool) -> None:
    runner.exit_on_sigterm()
    # Spawn before masking TERM so the held suite keeps its default TERM disposition.
    with os.fdopen(held_fd, "rb") as hold:
        suite = subprocess.Popen(  # noqa: S603 - fixed, offline suite stand-in
            [sys.executable, "-c", HELD_SUITE], stdin=hold
        )
    try:
        with (
            patch.object(runner.subprocess, "Popen", return_value=suite),
            patch.object(suite, "wait", _defer_term_in_wait(suite.wait, after_expiry=after_expiry)),
        ):
            runner.run_suite(8000, report.parent / "control", report=report)
    except KeyboardInterrupt:
        # A poll or wait here could reap the suite and hide a missed reap in run_suite.
        receipt = json.dumps([suite.returncode, report.exists()]).encode()
        os.write(sys.stdout.fileno(), receipt + b"\n")
        return
    raise AssertionError("run_suite returned instead of propagating SIGTERM interruption")


class HTTPRunnerLifecycleTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.report = self.directory / "report.json"
        self.valid = {
            "mode": "fixture",
            "run": {"exit_status": 0, "selected": 5, "finished": 5, "worker_crashes": 0},
            "completion": "completed",
            "transport": "streamable-http",
            "failed_gates": [],
            "tests": {name: {"outcome": "skipped"} for name in runner.UNPREPARED}
            | {"required-case": {"outcome": "passed"}},
        }
        expected = self.directory / "expected"
        expected.mkdir()
        (expected / "fixture.json").write_text(
            json.dumps(dict.fromkeys(self.valid["tests"], "passed"))
        )
        for name, value in (("REPORT", self.report), ("ACCEPTANCE", self.directory)):
            replacement = patch.object(runner, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)

    def run_with(self, report, exit_code):
        return self.run_capturing(report, exit_code)[0]

    def run_capturing(self, report, exit_code, *, expires_first=False):
        def wait(timeout: float | None = None):
            nonlocal expires_first
            if expires_first and timeout is not None:
                expires_first = False
                raise subprocess.TimeoutExpired("fixture suite", timeout)
            if report is not None:
                self.report.write_text(json.dumps(report))
            return exit_code

        process = Mock(wait=Mock(side_effect=wait), poll=Mock(return_value=exit_code))
        diagnostics = io.StringIO()
        with (
            patch.object(runner.subprocess, "Popen", return_value=process),
            redirect_stdout(io.StringIO()),
            redirect_stderr(diagnostics),
        ):
            return runner.run_suite(8000, self.directory / "control"), diagnostics.getvalue()

    def test_old_success_is_removed_before_a_run_that_writes_no_report(self):
        self.report.write_text(json.dumps(self.valid))
        self.assertEqual(
            self.run_capturing(None, 0), (2, "The suite exited 0 and wrote no report.\n")
        )
        self.assertFalse(self.report.exists())

    def test_a_complete_report_cannot_override_a_failed_process_after_a_wait_slice_expires(self):
        self.assertEqual(
            self.run_capturing(self.valid, 1, expires_first=True),
            (1, "The suite exited 1 although every outcome is the expected one.\n"),
        )
        self.assertEqual(json.loads(self.report.read_text()), self.valid)

    def test_zero_exit_still_requires_the_complete_remote_verdict(self):
        incomplete = self.valid | {
            "tests": {"required-case": {"outcome": "passed"}},
            "run": {"exit_status": 0, "selected": 1, "finished": 1, "worker_crashes": 0},
        }
        self.assertEqual(self.run_with(incomplete, 0), 1)
        self.assertEqual(self.run_capturing(self.valid, 0, expires_first=True), (0, ""))

    def test_zero_exit_cannot_override_an_incomplete_report_or_a_worker_crash(self):
        for run in (
            {"exit_status": 0, "selected": 6, "finished": 5, "worker_crashes": 0},
            {"exit_status": 0, "selected": 5, "finished": 5, "worker_crashes": 1},
        ):
            with self.subTest(run=run):
                code, diagnostics = self.run_capturing(self.valid | {"run": run}, 0)
                self.assertEqual(code, 2)
                self.assertTrue(diagnostics.endswith(" is an incomplete run; re-run it\n"))

    def test_a_suite_that_crashed_is_not_compared_and_says_so(self):
        for status in (2, 3, 5):  # interrupted, internal error, no tests collected
            with self.subTest(status=status):
                self.assertEqual(
                    self.run_capturing(self.valid, status),
                    (2, f"The suite exited {status} without a usable run.\n"),
                )

    def test_a_verdict_mismatch_names_each_difference(self):
        failed = json.loads(json.dumps(self.valid))
        failed["tests"]["required-case"]["outcome"] = "failed"
        failed |= {"transport": "stdio", "failed_gates": ["inventory"]}
        del failed["tests"][sorted(runner.UNPREPARED)[0]]
        failed["run"] |= {"selected": 4, "finished": 4}
        self.assertEqual(
            self.run_capturing(failed, 1),
            (
                1,
                (
                    "required-case: expected passed, observed failed\n"
                    f"{sorted(runner.UNPREPARED)[0]}: expected skipped, observed missing\n"
                    "transport: expected streamable-http, observed stdio\n"
                    "failed gates: inventory\n"
                ),
            ),
        )

    def test_operator_report_and_environment_are_isolated_from_default_ci_output(self):
        private = self.directory / "operator.json"
        self.report.write_text("Keep existing engineering result")
        observed = []

        def launch(command, **options):
            observed.append((command, options["env"]))
            private.write_text(json.dumps(self.valid))
            return Mock(wait=Mock(return_value=0), poll=Mock(return_value=0))

        with (
            patch.object(runner.subprocess, "Popen", side_effect=launch),
            redirect_stdout(io.StringIO()),
        ):
            result = runner.run_suite(
                8000,
                self.directory / "control",
                report=private,
                environment={
                    "PATH": "controlled-path",
                    "HOME": "isolated-home",
                    "NCI_SIP_DATA_DIR": "inherited-index",
                },
            )
        self.assertEqual(result, 0)
        self.assertEqual(self.report.read_text(), "Keep existing engineering result")
        command, environment = observed[0]
        self.assertIn("--report=" + str(private), command)
        self.assertEqual(
            environment,
            {
                "PATH": "controlled-path",
                "HOME": "isolated-home",
                "NCI_SIP_ACCEPTANCE_URL": "http://127.0.0.1:8000/mcp",
                "NCI_SIP_ACCEPTANCE_MODE": "fixture",
                "NCI_SIP_ACCEPTANCE_PREPARED": "1",
                "NCI_SIP_ACCEPTANCE_SECURITY_SERVER": shlex.join(
                    [sys.executable, str(runner.ROOT / "scripts/permissions_fixture.py")]
                ),
                "NCI_SIP_ACCEPTANCE_STATE_HOOK": shlex.join(
                    [
                        sys.executable,
                        "-m",
                        "scripts.acceptance_http",
                        "state",
                        str(self.directory / "control"),
                    ]
                ),
                "PYTHONPATH": str(runner.ROOT),
            },
        )

    def test_one_deferred_sigterm_reaps_the_suite_before_propagating(self):
        for after_expiry in (False, True):
            with self.subTest(after_expiry=after_expiry):
                self._assert_deferred_term_reaps_suite(after_expiry=after_expiry)

    def _assert_deferred_term_reaps_suite(self, *, after_expiry: bool) -> None:
        keeper, held = socket.socketpair()
        with keeper, held:
            keeper.settimeout(SIGNAL_TEST_SECONDS)
            driver = subprocess.Popen(  # noqa: S603 - fixed runner of the owned suite stand-in
                [
                    sys.executable,
                    "-c",
                    (
                        "import runpy, sys; from pathlib import Path; "
                        f"runpy.run_path(sys.argv[1])[{_drive_deferred_term.__name__!r}]"
                        "(Path(sys.argv[2]), int(sys.argv[3]), after_expiry=sys.argv[4] == '1')"
                    ),
                    str(Path(__file__).resolve()),
                    str(self.report),
                    str(held.fileno()),
                    str(int(after_expiry)),
                ],
                cwd=runner.ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(held.fileno(),),
            )
            try:
                held.close()
                self._assert_held_suite_is_live(keeper)
                if driver.stdout is None:
                    self.fail("runner stdout was not captured")
                markers = (EXPIRED_WAIT, MASKED_WAIT) if after_expiry else (MASKED_WAIT,)
                for marker in markers:
                    self.assertTrue(
                        select.select([driver.stdout], [], [], SIGNAL_TEST_SECONDS)[0],
                        f"runner did not publish {marker!r}",
                    )
                    self.assertEqual(os.read(driver.stdout.fileno(), len(marker)), marker)
                driver.send_signal(signal.SIGTERM)
                output, error = self._reap_receipt(driver, keeper)
                self.assertEqual((driver.returncode, error), (0, b""), error)
                pending, receipt = output.splitlines()
                self.assertEqual(pending, PENDING_TERM.rstrip())
                self.assertEqual(json.loads(receipt), [-signal.SIGTERM, False])
            finally:
                # EOF releases the held suite only after the outcome is observed, including red.
                keeper.close()
                try:
                    driver.communicate(timeout=SIGNAL_TEST_SECONDS)
                except subprocess.TimeoutExpired:
                    driver.kill()
                    driver.wait(timeout=SIGNAL_TEST_SECONDS)
                    raise

    def _reap_receipt(
        self, driver: subprocess.Popen[bytes], keeper: socket.socket
    ) -> tuple[bytes, bytes]:
        try:
            return driver.communicate(input=b"r", timeout=SIGNAL_TEST_SECONDS)
        except subprocess.TimeoutExpired as error:
            self.assertEqual(error.output, PENDING_TERM, error.stderr)
            self._assert_held_suite_is_live(keeper)
            self.fail("run_suite left the held suite alive after one pending SIGTERM")

    def _assert_held_suite_is_live(self, keeper: socket.socket) -> None:
        # A reply proves the held child is live; a PID probe cannot exclude a zombie.
        keeper.sendall(b"?")
        self.assertEqual(keeper.recv(1), b"!")


class HTTPRunnerServerLogTest(unittest.TestCase):
    HEADING = "Owned server log, last 65536 bytes:\n"

    def run_with_status(self, status, content='{"event": "call_completed"}\n', *, error=None):
        class Server:
            port = 8000

            def __init__(self, _environment, log, **_options):
                self.log = log

            def __enter__(self):
                self.log.write_text(content)
                return self

            def __exit__(self, *_exception):
                return False

        diagnostics = io.StringIO()
        with (
            patch.object(runner, "prepare"),
            patch.object(runner, "OwnedServer", Server),
            patch.object(runner, "run_suite", return_value=status, side_effect=error),
            redirect_stderr(diagnostics),
        ):
            if error is None:
                self.assertEqual(runner.run(), status)
            else:
                with self.assertRaises(type(error)):
                    runner.run()
        return diagnostics.getvalue()

    def test_a_failed_run_ends_with_the_tail_of_the_owned_server_log(self):
        self.assertEqual(self.run_with_status(1), self.HEADING + '{"event": "call_completed"}\n')
        long = "a" * 10 + "b" * 65536
        self.assertEqual(self.run_with_status(1, long), self.HEADING + "b" * 65536)

    def test_an_interrupted_run_still_ends_with_the_server_log_tail(self):
        diagnostics = self.run_with_status(None, error=KeyboardInterrupt())
        self.assertEqual(diagnostics, self.HEADING + '{"event": "call_completed"}\n')

    def test_a_successful_run_prints_no_server_log(self):
        self.assertEqual(self.run_with_status(0), "")
