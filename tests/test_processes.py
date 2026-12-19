"""The shared process helpers reap what they own and bound every wait."""

import contextlib
import io
import os
import select
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import processes
from scripts.processes import SERVER_LOG_TAIL_BYTES, print_server_log_tail, stop, wait_until

IGNORES_TERMINATION = (
    "import signal,threading; signal.signal(signal.SIGTERM,signal.SIG_IGN); "
    "print('ready',flush=True); threading.Event().wait(90)"
)


def read_output(process):
    # Each child publishes a short record in a single write. Read available bytes, not a
    # line that might never be finished, and bound the observation even when output is absent.
    if not select.select([process.stdout], [], [], 5)[0]:
        raise TimeoutError("Test child did not publish output or close its pipe")
    return os.read(process.stdout.fileno(), 64)


def reap(process):
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)


@contextlib.contextmanager
def spawn(script: str):
    process = subprocess.Popen(  # noqa: S603 - fixed test child, reaped by the caller
        [sys.executable, "-c", script], stdout=subprocess.PIPE
    )
    try:
        if read_output(process) != b"ready\n":
            raise RuntimeError("Test child did not publish readiness")
        yield process
    finally:
        reap(process)
        process.stdout.close()


class SlowToExit:
    """A stand-in process that ignores SIGTERM, finishes with code 7 once the wait given to it
    is at least `grace` seconds, and dies of SIGKILL otherwise."""

    def __init__(self, grace: float) -> None:
        self.grace = grace
        self.returncode = None
        self.killed = False
        self.waits = []

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        self.killed = sig == signal.SIGKILL

    def wait(self, timeout):
        self.waits.append(timeout)
        if self.killed:
            self.returncode = -signal.SIGKILL
        elif timeout >= self.grace:
            self.returncode = 7
        else:
            raise subprocess.TimeoutExpired("slow", timeout)
        return self.returncode


class StopTest(unittest.TestCase):
    def test_owned_group_kill_and_reap_still_run_after_delayed_term_grace(self):
        leader = subprocess.Popen(  # noqa: S603 - fixed owned TERM-resistant child
            [sys.executable, "-c", IGNORES_TERMINATION],
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
        now = 0.0
        reap_budgets = []
        wait = leader.wait

        def delayed_grace(predicate, _seconds, **_kwargs):
            nonlocal now
            self.assertFalse(predicate(), "The ready leader did not ignore TERM")
            # Advance only the cleanup clock: simulate a pause longer than both budgets.
            now += 3 * processes.STOP_SECONDS
            return False

        def observe_reap(timeout=None):
            reap_budgets.append(timeout)
            return wait(timeout=timeout)

        try:
            self.assertEqual(read_output(leader), b"ready\n")
            with (
                patch.object(processes, "monotonic", side_effect=lambda: now),
                patch.object(processes, "wait_until", side_effect=delayed_grace),
                patch.object(leader, "wait", side_effect=observe_reap),
                io.BytesIO() as lifeline,
            ):
                try:
                    processes.stop_owned_group(leader, lifeline)
                except ExceptionGroup as failure:
                    self.fail(
                        f"Delayed grace prevented KILL and bounded reap: {failure.exceptions}"
                    )
            self.assertEqual(leader.returncode, -signal.SIGKILL)
            self.assertEqual(reap_budgets, [processes.STOP_SECONDS])
            with self.assertRaises(ChildProcessError):
                os.waitpid(leader.pid, os.WNOHANG)
        finally:
            reap(leader)
            leader.stdout.close()

    def test_a_child_that_ignores_termination_is_killed_and_reaped(self):
        with spawn(IGNORES_TERMINATION) as process:
            wait = process.wait
            offers = []
            stopped = False

            def observe_wait(timeout=None):
                offers.append(timeout)
                # The ready child demonstrably ignores TERM. Expire only its grace wait;
                # the final wait still has the full reap budget even under a bound mutation.
                return wait(timeout=0 if len(offers) == 1 else 10)

            with (
                patch.object(process, "wait", observe_wait),
                contextlib.suppress(subprocess.TimeoutExpired),
            ):
                stop(process)
                stopped = True
            self.assertEqual(offers, [10, 10])
            self.assertEqual(process.returncode, -signal.SIGKILL)
            self.assertTrue(stopped)

    def test_a_slow_child_gets_its_full_grace_period_before_it_is_killed(self):
        # Exits by itself, but only if it is allowed to wait at least ten seconds after SIGTERM.
        process = SlowToExit(grace=10)
        stop(process)
        self.assertEqual(process.returncode, 7)

    def test_a_child_outliving_its_grace_period_is_waited_for_ten_seconds_twice(self):
        process = SlowToExit(grace=11)
        stop(process)
        self.assertEqual(process.waits, [10, 10])
        self.assertEqual(process.returncode, -signal.SIGKILL)

    def test_a_cooperative_child_is_terminated(self):
        code = "import threading; print('ready',flush=True); threading.Event().wait(90)"
        with spawn(code) as process:
            stop(process)
            self.assertEqual(process.returncode, -signal.SIGTERM)

    def test_a_finished_child_is_left_alone(self):
        with spawn("print('ready',flush=True)") as process:
            process.wait(timeout=5)
            stop(process)
            self.assertEqual(process.returncode, 0)

    def test_group_stop_kills_a_descendant_that_outlives_its_leader(self):
        # The descendant keeps stderr (the observed pipe) open; its separate stdout
        # lets the leader acknowledge readiness only after SIGTERM is ignored.
        script = (
            "import os,select,subprocess,sys; "
            f"child = subprocess.Popen([sys.executable, '-c', {IGNORES_TERMINATION!r}], "
            "stdout=subprocess.PIPE, stderr=sys.stdout); "
            "assert select.select([child.stdout], [], [], 5)[0]; "
            "assert os.read(child.stdout.fileno(), 64) == b'ready\\n'; "
            "print(child.pid, flush=True)"
        )
        leader = subprocess.Popen(  # noqa: S603 - fixed test leader, reaped by stop
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
        descendant = None
        pipe_closed = False
        try:
            descendant = int(read_output(leader))
            self.assertGreater(descendant, 0)
            leader.wait(timeout=5)
            stop(leader, group=True)
            self.assertTrue(
                select.select([leader.stdout], [], [], 5)[0],
                "The descendant survived the group stop",
            )
            self.assertEqual(os.read(leader.stdout.fileno(), 1), b"")
            pipe_closed = True
        finally:
            if descendant is not None and descendant > 0 and not pipe_closed:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(descendant, signal.SIGKILL)
            reap(leader)
            leader.stdout.close()


class WaitUntilTest(unittest.TestCase):
    def test_true_as_soon_as_the_predicate_holds(self):
        answers = iter((False, False, True))
        self.assertTrue(wait_until(lambda: next(answers), 5, interval=0))
        self.assertEqual(list(answers), [])

    def test_false_when_the_deadline_passes_first(self):
        with patch("scripts.processes.time.monotonic", side_effect=(0, 0, 10.5)):
            self.assertFalse(wait_until(lambda: False, 10, interval=0))

    def test_a_predicate_true_at_once_is_not_delayed_by_a_spent_deadline(self):
        self.assertTrue(wait_until(lambda: True, 0, interval=0))

    def test_a_predicate_error_propagates(self):
        def broken():
            raise OSError("probe failed")

        with self.assertRaisesRegex(OSError, "probe failed"):
            wait_until(broken, 5, interval=0)


class ExitOnSigtermTest(unittest.TestCase):
    def test_sigterm_raises_keyboard_interrupt(self):
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "cleaned"
            script = """
import os
import signal
import sys
from pathlib import Path

from scripts.processes import exit_on_sigterm

exit_on_sigterm()
term = {signal.SIGTERM}
signal.pthread_sigmask(signal.SIG_BLOCK, term)
try:
    print('ready', flush=True)
    assert os.read(0, 1) == b'p'
    assert signal.SIGTERM in signal.sigpending()
    print('pending', flush=True)
    assert os.read(0, 1) == b'r'
    signal.pthread_sigmask(signal.SIG_UNBLOCK, term)
    raise AssertionError('pending SIGTERM did not interrupt')
except KeyboardInterrupt:
    print('interrupted', flush=True)
    Path(sys.argv[1]).write_text('cleaned')
"""
            child = subprocess.Popen(  # noqa: S603 - fixed test child
                [sys.executable, "-c", script, str(marker)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=Path(__file__).parents[1],
            )
            try:
                self.assertEqual(read_output(child), b"ready\n")
                child.send_signal(signal.SIGTERM)
                child.stdin.write(b"p")
                child.stdin.flush()
                self.assertEqual(read_output(child), b"pending\n")
                try:
                    # Open the gate before waiting for the handler and cleanup.
                    output, error = child.communicate(input=b"r", timeout=10)
                except subprocess.TimeoutExpired as timeout:
                    timeout.add_note(
                        f"Before fallback reap after pending TERM: stdout={timeout.output!r}; "
                        f"stderr={timeout.stderr!r}; cleaned file exists={marker.exists()}"
                    )
                    raise
                self.assertEqual((output, child.returncode, error), (b"interrupted\n", 0, b""))
            finally:
                reap(child)
                child.stdin.close()
                child.stdout.close()
                child.stderr.close()
            self.assertEqual(marker.read_text(), "cleaned")

    def test_a_second_sigterm_during_cleanup_does_not_interrupt_unwinding(self):
        script = """
import os
import signal

from scripts.processes import exit_on_sigterm

exit_on_sigterm()
term = {signal.SIGTERM}
signal.pthread_sigmask(signal.SIG_BLOCK, term)
try:
    signal.raise_signal(signal.SIGTERM)
    assert signal.SIGTERM in signal.sigpending()
    print('ready', flush=True)
    # Do not let the pending TERM start unwinding until the parent opens the gate.
    assert os.read(0, 1) == b'r'
    signal.pthread_sigmask(signal.SIG_UNBLOCK, term)
    raise AssertionError('first SIGTERM did not unwind')
except KeyboardInterrupt:
    print('cleaning', flush=True)
    # This TERM is unmasked and arrives before cleanup can finish.
    signal.raise_signal(signal.SIGTERM)
    print('cleaned', flush=True)
"""
        child = subprocess.Popen(  # noqa: S603 - fixed test child, reaped below
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=Path(__file__).parents[1],
        )
        try:
            # Release the pending TERM without waiting for output that requires the release.
            # Read the whole transcript; several markers can arrive in one pipe read.
            try:
                output, error = child.communicate(input=b"r", timeout=10)
            except subprocess.TimeoutExpired as timeout:
                timeout.add_note(
                    f"Before fallback reap: stdout={timeout.output!r}; stderr={timeout.stderr!r}"
                )
                raise
            self.assertEqual(
                (output, child.returncode, error),
                (b"ready\ncleaning\ncleaned\n", 0, b""),
            )
        finally:
            reap(child)
            child.stdin.close()
            child.stdout.close()
            child.stderr.close()


class PrintServerLogTailTest(unittest.TestCase):
    def tail(self, log: Path) -> str:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            print_server_log_tail(log)
        return stderr.getvalue()

    def test_a_log_that_was_never_written_prints_nothing(self):
        with TemporaryDirectory() as directory:
            self.assertEqual(self.tail(Path(directory) / "server.log"), "")

    def test_the_tail_is_the_last_bytes_and_undecodable_bytes_are_replaced(self):
        with TemporaryDirectory() as directory:
            log = Path(directory) / "server.log"
            log.write_bytes(b"early" + b"a" * SERVER_LOG_TAIL_BYTES + b"\xff end")
            self.assertEqual(
                self.tail(log),
                f"Owned server log, last {SERVER_LOG_TAIL_BYTES} bytes:\n"
                + "a" * (SERVER_LOG_TAIL_BYTES - 5)
                + "� end",
            )
