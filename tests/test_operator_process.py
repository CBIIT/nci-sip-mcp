"""Cancellation and deadlines terminate only the worker process group created for this job."""

import errno
import json
import logging
import os
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import unittest
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from scripts import operator_process
from scripts.operator_process import LIFELINE, MAX_REPORT_BYTES, _wait, run_owned
from scripts.operator_worker import clean_environment
from scripts.processes import STOP_SECONDS, StopConfirmation, StopObservation, wait_until

WAIT_IN_CHILD = "import threading; threading.Event().wait(90)"
OBSERVE_EXIT = os.WEXITED | os.WNOHANG | os.WNOWAIT


def assert_terminal_worker_group(pid: int) -> None:
    if not wait_until(lambda: os.waitid(os.P_PID, pid, OBSERVE_EXIT) is not None, 5, interval=0.01):
        raise AssertionError("Owned worker did not exit before TERM")
    # This census is independent of the production anchor and state classifier.
    snapshot = subprocess.run(
        ["/bin/ps", "-ax", "-o", "pgid=,state="],
        capture_output=True,
        check=True,
        text=True,
        timeout=5,
    )
    states = [
        state for group, state in map(str.split, snapshot.stdout.splitlines()) if int(group) == pid
    ]
    if not states or not all(state.startswith("Z") for state in states):
        raise AssertionError(f"Expected a nonempty zombie-only group, found {states}")


def stop_at_terminal_term(
    owned_pid: Callable[[], int], release: Callable[[], None], *, inject: bool
):
    killpg = os.killpg

    def signal_group(pgid: int, sig: int) -> None:
        if sig == signal.SIGTERM and pgid == owned_pid():
            release()
            assert_terminal_worker_group(pgid)
            if inject:
                raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        killpg(pgid, sig)

    return patch.object(os, "killpg", side_effect=signal_group)


def reap_test_worker(pid: int) -> None:
    # If run_owned failed before reaping, retain ownership while cleaning up the test child.
    with suppress(ChildProcessError):
        if os.waitid(os.P_PID, pid, OBSERVE_EXIT) is None:
            os.kill(pid, signal.SIGKILL)
        if not wait_until(lambda: os.waitpid(pid, os.WNOHANG)[0] == pid, 5, interval=0.01):
            raise AssertionError("Test worker remained unreaped")


@contextmanager
def worker_connection():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(10)
        yield listener


def connect_to(listener):
    return (
        "import socket; ready = socket.socket(); ready.settimeout(90); "
        f"ready.connect({listener.getsockname()!r}); "
    )


def start_call(call, *args, **kwargs):
    # A broken teardown must not make executor shutdown wait beyond the hang guard.
    result = Future()

    def run():
        try:
            value = call(*args, **kwargs)
        except BaseException as error:  # noqa: BLE001 - forward to the waiting test
            result.set_exception(error)
        else:
            result.set_result(value)

    threading.Thread(target=run, daemon=True).start()
    return result


@contextmanager
def record_workers():
    started = []
    recorded = threading.Event()

    class Recording(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            started.append(self)
            recorded.set()

    try:
        # Record the worker launch, not a later diagnostic ps subprocess.
        with patch("scripts.operator_process.Popen", Recording):
            yield started, recorded
    finally:
        for process in started:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


@contextmanager
def observe_log_copy(byte_count):
    processed = threading.Event()
    real_read = os.read
    received = 0

    def read(descriptor, size):
        nonlocal received
        if threading.current_thread().name != "validation-worker-log":
            return real_read(descriptor, size)
        # A new read means the copier has processed the previous chunk. This notification
        # still happens if the copier forgets to flush; the test reads the actual file.
        if received >= byte_count:
            processed.set()
        chunk = real_read(descriptor, size)
        received += len(chunk)
        return chunk

    with patch("scripts.operator_process.os", SimpleNamespace(**(vars(os) | {"read": read}))):
        yield processed


@contextmanager
def observe_log_join(*, drain=False):
    offers = []
    copiers = []
    real_join = threading.Thread.join

    def join(thread, timeout=None):
        if thread.name != "validation-worker-log":
            return real_join(thread, timeout)
        offers.append(timeout)
        copiers.append(thread)
        # The holder has acknowledged readiness before the leader exits. Expire this one
        # wait deterministically while the real copier remains blocked on the held pipe.
        return real_join(thread, 0)

    try:
        with patch.object(threading.Thread, "join", join):
            yield offers
    finally:
        if drain:
            for thread in copiers:
                real_join(thread, 5)


def leader_with_descendant(holder, *, detached, child_code):
    # The descendant inherits the worker's stderr (the log pipe). Its private stdout
    # acknowledges readiness to the leader without releasing the held pipe.
    return (
        "import os,select,subprocess,sys; from pathlib import Path; "
        f"child = subprocess.Popen([sys.executable, '-c', {child_code!r}], "
        f"stdout=subprocess.PIPE, start_new_session={detached}); "
        f"Path({str(holder)!r}).write_text(str(child.pid)); "
        "assert select.select([child.stdout], [], [], 10)[0]; "
        "assert os.read(child.stdout.fileno(), 64) == b'ready\\n'"
    )


@contextmanager
def detached_log_holder(directory):
    holder = directory / "holder"
    with worker_connection() as listener:
        code = leader_with_descendant(
            holder,
            detached=True,
            child_code=f"{connect_to(listener)}print('ready', flush=True); ready.recv(1)",
        )
        try:
            yield code, listener
        finally:
            if holder.exists():
                with suppress(ProcessLookupError):
                    os.kill(int(holder.read_text()), signal.SIGKILL)


class OperatorProcessTest(unittest.TestCase):
    def test_terminal_group_stop_keeps_cancellation_and_reaps_the_worker(self):
        for inject in (True, False):
            with self.subTest(inject=inject), TemporaryDirectory() as temporary:
                self.assert_terminal_cancellation(Path(temporary), inject=inject)

    def assert_terminal_cancellation(self, directory: Path, *, inject: bool) -> None:
        cancelled = threading.Event()
        with worker_connection() as listener:
            code = (
                f"import os; {connect_to(listener)}"
                "ready.sendall(f'{os.getpid()}\\n'.encode()); ready.recv(1); raise SystemExit(7)"
            )
            result = start_call(
                run_owned,
                [sys.executable, "-c", code],
                directory=directory,
                environment=clean_environment(directory),
                seconds=60,
                cancelled=cancelled,
            )
            connection, _ = listener.accept()
            with connection, connection.makefile("rb") as stream:
                connection.settimeout(5)
                pid = int(stream.readline())
                try:
                    with stop_at_terminal_term(
                        lambda: pid, lambda: connection.sendall(b"x"), inject=inject
                    ):
                        cancelled.set()
                        outcome = result.result(timeout=30)
                    self.assertEqual(
                        outcome, {"state": "cancelled", "exit_code": 7, "reason": "cancelled"}
                    )
                    with self.assertRaises(ChildProcessError):
                        os.waitid(os.P_PID, pid, OBSERVE_EXIT)
                finally:
                    if result.done():
                        reap_test_worker(pid)

    def test_running_cancellation_reaps_normal_and_sigterm_resistant_workers(self):
        for resistant in (False, True):
            with self.subTest(resistant=resistant), TemporaryDirectory() as temporary:
                directory = Path(temporary)
                late = directory / "late"
                handler = "signal.SIG_IGN" if resistant else "signal.SIG_DFL"
                cancelled = threading.Event()
                with worker_connection() as listener, record_workers() as recording:
                    started, recorded = recording
                    code = (
                        "import signal; "
                        f"signal.signal(signal.SIGTERM, {handler}); {connect_to(listener)}"
                        "ready.recv(1); "
                        f"open({str(late)!r},'w').write('unexpected')"
                    )
                    future = start_call(
                        run_owned,
                        [sys.executable, "-c", code],
                        directory=directory,
                        environment=clean_environment(directory),
                        seconds=60,
                        cancelled=cancelled,
                    )
                    try:
                        connection, _ = listener.accept()
                        with connection:
                            self.assertTrue(recorded.wait(5))
                            self.assert_running_cancellation(
                                future, started[0], cancelled, resistant
                            )
                            self.assertFalse(late.exists())
                    finally:
                        cancelled.set()

    def assert_running_cancellation(self, future, process, cancelled, resistant):
        offers = []

        def observe_grace(predicate, seconds, *, interval):
            offers.append(seconds)
            # Only the ready, TERM-resistant worker gets an injected grace expiry.
            return wait_until(predicate, 0 if resistant else seconds, interval=interval)

        with patch("scripts.processes.wait_until", side_effect=observe_grace):
            cancelled.set()
            result = future.result(timeout=30)
        self.assertEqual(offers, [10])
        self.assertEqual((result["state"], result["reason"]), ("cancelled", "cancelled"))
        self.assertEqual(
            result["exit_code"], 128 + (signal.SIGKILL if resistant else signal.SIGTERM)
        )
        with self.assertRaises(ProcessLookupError):
            os.kill(process.pid, 0)

    def test_successful_worker_cannot_bypass_report_size_or_symlink_checks(self):
        for linked, reason in ((False, "output_limit"), (True, "invalid_evidence")):
            with self.subTest(linked=linked), TemporaryDirectory() as temporary:
                directory = Path(temporary)
                bundle = directory / "bundle"
                bundle.mkdir()
                private = directory / "private"
                private.write_text("PRIVATE-CANARY")
                report = bundle / "report.json"
                if linked:
                    report.symlink_to(private)
                else:
                    with report.open("wb") as stream:
                        stream.truncate(MAX_REPORT_BYTES + 1)
                result = run_owned(
                    [sys.executable, "-c", "pass"],
                    directory=directory,
                    environment=clean_environment(directory),
                    seconds=5,
                    cancelled=threading.Event(),
                )
                self.assertEqual((result["state"], result["reason"]), ("failed", reason))
                self.assertEqual(private.read_text(), "PRIVATE-CANARY")

    def test_a_report_that_appears_as_the_worker_exits_is_still_judged(self):
        # The worker is seen running with no report, then finished with a linked one: only the
        # check after the wait can see it.
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "bundle").mkdir()
            (directory / "private").write_text("PRIVATE-CANARY")
            answers = [None, 0]

            def observe(_pid):
                answer = answers.pop(0)
                if answer is not None:
                    (directory / "bundle/report.json").symlink_to(directory / "private")
                return answer

            with patch("scripts.operator_process.observe_exit", side_effect=observe):
                reason = _wait(SimpleNamespace(pid=123), directory, 5, threading.Event())
        self.assertEqual(reason, "invalid_evidence")

    def test_normal_worker_exit_stops_a_descendant_that_ignores_termination(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with worker_connection() as listener, record_workers():
                child_code = (
                    "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                    f"{connect_to(listener)}print('ready', flush=True); ready.recv(1)"
                )
                leader_code = leader_with_descendant(
                    directory / "child.pid", detached=False, child_code=child_code
                )
                future = start_call(
                    run_owned,
                    [sys.executable, "-c", leader_code],
                    directory=directory,
                    environment=clean_environment(directory),
                    seconds=15,
                    cancelled=threading.Event(),
                )
                connection, _ = listener.accept()
                with connection:
                    self.assertEqual(future.result(timeout=30)["state"], "completed")
                    self.assertTrue(
                        select.select([connection], [], [], 5)[0],
                        "Owned descendant survived normal worker completion",
                    )
                    connection.settimeout(5)
                    self.assertEqual(connection.recv(1), b"")

    def test_lost_parent_pipe_stops_the_owned_worker_without_a_pid_file(self):
        read_fd, write_fd = os.pipe()
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            code = (
                "from scripts.operator_process import watch_parent; import signal; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                f"watch_parent(); print('ready', flush=True); {WAIT_IN_CHILD}"
            )
            child = subprocess.Popen(  # noqa: S603 - owned lifeline test worker
                [sys.executable, "-c", code],
                pass_fds=(read_fd,),
                start_new_session=True,
                env=clean_environment(directory) | {LIFELINE: str(read_fd)},
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            os.close(read_fd)
            try:
                self.assertTrue(select.select([child.stdout], [], [], 5)[0])
                self.assertEqual(os.read(child.stdout.fileno(), 64), b"ready\n")
                os.close(write_fd)
                write_fd = -1
                with suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=5)
                self.assertEqual(child.returncode, -signal.SIGKILL)
            finally:
                if write_fd >= 0:
                    os.close(write_fd)
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=5)
                child.stdout.close()

    def test_deadline_reaps_owned_worker_and_does_not_claim_success(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with worker_connection() as listener, record_workers() as recording:
                started, _ = recording
                offers = []

                def expire_after_readiness(predicate, seconds, *, interval):
                    offers.append(seconds)
                    connection, _ = listener.accept()
                    connection.close()
                    # Check the real predicate once with an already-expired deadline.
                    return wait_until(predicate, 0, interval=interval)

                code = f"{connect_to(listener)}{WAIT_IN_CHILD}"
                with patch("scripts.operator_process.wait_until", expire_after_readiness):
                    result = run_owned(
                        [sys.executable, "-c", code],
                        directory=directory,
                        environment=clean_environment(directory),
                        seconds=1,
                        cancelled=threading.Event(),
                    )
                self.assertEqual(offers, [1])
                self.assertEqual(result["state"], "failed")
                self.assertEqual(result["reason"], "deadline")
                self.assertNotEqual(result["exit_code"], 0)
                self.assertEqual(len(started), 1)
                # Reaped by run_owned: the handle has a return code and the PID is gone.
                self.assertIsNotNone(started[0].returncode)
                with self.assertRaises(ProcessLookupError):
                    os.kill(started[0].pid, 0)

    def test_already_cancelled_job_starts_no_process(self):
        cancelled = threading.Event()
        cancelled.set()
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            marker = directory / "started"
            result = run_owned(
                [sys.executable, "-c", f"open({str(marker)!r},'w').write('started')"],
                directory=directory,
                environment=clean_environment(directory),
                seconds=5,
                cancelled=cancelled,
            )
            self.assertFalse(marker.exists())
        self.assertEqual(result["state"], "cancelled")
        self.assertIsNone(result["exit_code"])

    def test_normal_completion_keeps_actual_nonzero_exit_without_a_retry(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            result = run_owned(
                [sys.executable, "-c", "raise SystemExit(7)"],
                directory=directory,
                environment=clean_environment(directory),
                seconds=5,
                cancelled=threading.Event(),
            )
        self.assertEqual(result, {"state": "failed", "exit_code": 7, "reason": "worker_failed"})


class WorkerLogTest(unittest.TestCase):
    PART = 512 * 1024  # the documented bound: the first and the last 512 KiB

    def run_worker(self, directory, code, *, cancelled=None, seconds=60, stop_observation=None):
        return run_owned(
            [sys.executable, "-c", code],
            directory=directory,
            environment=clean_environment(directory),
            seconds=seconds,
            cancelled=cancelled or threading.Event(),
            stop_observation=stop_observation,
        )

    def test_worker_lifeline_reaches_eof_before_log_drain(self):
        readers: list[int] = []
        observed: list[bytes] = []
        start, join = operator_process._start, operator_process._LogCopy.join

        def watch_lifeline(command, environment, lifeline, log, **kwargs):
            reader = os.dup(lifeline)
            self.addCleanup(os.close, reader)
            readers.append(reader)
            return start(command, environment, lifeline, log, **kwargs)

        def join_after_eof(copier):
            (reader,) = readers
            self.assertTrue(select.select([reader], [], [], 0)[0], "Lifeline open at log drain")
            observed.append(os.read(reader, 1))
            join(copier)

        with (
            TemporaryDirectory() as temporary,
            patch.object(operator_process, "_start", side_effect=watch_lifeline),
            patch.object(operator_process._LogCopy, "join", join_after_eof),
        ):
            self.assertEqual(self.run_worker(Path(temporary), "pass")["state"], "completed")
        self.assertEqual(observed, [b""])

    def test_denied_term_closes_lifeline_before_the_bounded_reap(self):
        for copier_fails in (False, True):
            with self.subTest(copier_fails=copier_fails):
                self.assert_denied_term_reap(copier_fails=copier_fails)

    def assert_denied_term_reap(self, *, copier_fails: bool) -> None:
        denial = PermissionError(errno.EPERM, "TERM denied")
        reap_error = subprocess.TimeoutExpired("owned worker", 0)
        cancelled = threading.Event()
        copier_can_fail = threading.Event()
        stop = StopObservation()
        readers: list[int] = []
        budgets: list[float] = []
        start = operator_process._start

        def watch_lifeline(command, environment, lifeline, log, **kwargs):
            reader = os.dup(lifeline)
            self.addCleanup(os.close, reader)
            readers.append(reader)
            return start(command, environment, lifeline, log, **kwargs)

        def fail_copier(_source, _log):
            self.assertTrue(copier_can_fail.wait(5), "Test did not release copier startup")
            raise RuntimeError("Copier could not start")

        with (
            TemporaryDirectory() as temporary,
            worker_connection() as listener,
            record_workers() as (workers, recorded),
            patch.object(operator_process, "_start", side_effect=watch_lifeline),
            patch.object(
                operator_process._LogCopy,
                "join",
                side_effect=AssertionError("Log join attempted after a failed stop"),
            ),
            patch.object(operator_process, "_LogCopy", side_effect=fail_copier)
            if copier_fails
            else nullcontext(),
        ):
            code = (
                "from scripts.operator_process import watch_parent; watch_parent(); "
                f"{connect_to(listener)}ready.recv(1)"
            )
            result = start_call(
                self.run_worker, Path(temporary), code, cancelled=cancelled, stop_observation=stop
            )
            connection, _ = listener.accept()
            with connection:
                self.assertTrue(recorded.wait(5))
                worker = workers[0]
                wait = worker.wait

                def reap_after_eof(timeout=None):
                    (reader,) = readers
                    self.assertTrue(select.select([reader], [], [], 0)[0], "Lifeline open at reap")
                    self.assertEqual(os.read(reader, 1), b"")
                    self.assertGreater(timeout, 0)
                    self.assertLessEqual(timeout, 2 * STOP_SECONDS)
                    budgets.append(timeout)
                    code = wait(timeout=timeout)
                    if copier_fails:
                        # Exercise the reported reap failure without leaving a live test child.
                        raise reap_error
                    return code

                try:
                    with (
                        patch("scripts.processes.os.killpg", side_effect=denial) as send,
                        patch.object(worker, "wait", side_effect=reap_after_eof),
                        self.assertRaises(PermissionError) as raised,
                    ):
                        copier_can_fail.set()
                        cancelled.set()
                        result.result(timeout=30)
                    self.assert_denial_and_reap_error(
                        raised.exception, denial, reap_error, copier_fails
                    )
                    self.assertIs(
                        stop.confirmation,
                        StopConfirmation.GROUP_SIGNAL_DENIED,
                        "Denied stop did not reach the caller's observation",
                    )
                    send.assert_called_once_with(worker.pid, signal.SIGTERM)
                    self.assertEqual(len(budgets), 1)
                    self.assertEqual(worker.returncode, -signal.SIGKILL)
                    with self.assertRaises(ChildProcessError):
                        os.waitid(os.P_PID, worker.pid, OBSERVE_EXIT)
                finally:
                    if worker.returncode is None:
                        wait(timeout=5)

    def assert_denial_and_reap_error(self, observed, denial, reap_error, copier_fails):
        if not copier_fails:
            self.assertIs(observed, denial)
            return
        cause = observed.__cause__
        if not isinstance(cause, ExceptionGroup):
            self.fail(f"Expected original denial and reap error, received {cause!r}")
        self.assertEqual(cause.exceptions, (denial, reap_error))

    def test_worker_output_is_kept_in_a_private_job_log_bounded_to_its_head_and_tail(self):
        part = self.PART
        flood = f"sys.stdout.buffer.write(b'H' * {part} + b'x' * {part} + b'T' * {part})"
        for output, expected in (
            ("sys.stdout.write('OUT\\n')", b"ERR\nOUT\n"),
            (
                flood,
                b"ERR\n"
                + b"H" * (part - 4)
                + f"\n[worker.log: {part + 4} bytes omitted]\n".encode()
                + b"T" * part,
            ),
        ):
            with self.subTest(size=len(expected)), TemporaryDirectory() as temporary:
                directory = Path(temporary)
                code = (
                    "import sys; sys.stderr.write('ERR\\n'); sys.stderr.flush(); "
                    f"{output}; sys.stdout.flush(); sys.exit(3)"
                )
                result = self.run_worker(directory, code)
                log = directory / "worker.log"
                self.assertEqual(
                    result, {"state": "failed", "exit_code": 3, "reason": "worker_failed"}
                )
                self.assertTrue(log.is_file())
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)
                self.assertEqual(log.read_bytes(), expected)

    def test_a_cancelled_worker_flooding_its_output_is_reaped_and_its_log_kept(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            log = directory / "worker.log"
            cancelled = threading.Event()
            with (
                worker_connection() as listener,
                observe_log_copy(self.PART) as processed,
                record_workers() as recording,
            ):
                started, recorded = recording
                code = (
                    "import signal,sys; signal.alarm(90); "
                    f"sys.stdout.buffer.write(b'x' * {3 * self.PART}); sys.stdout.flush(); "
                    f"{connect_to(listener)}\n"
                    "while True: sys.stdout.buffer.write(b'x' * 65536); sys.stdout.flush()"
                )
                future = start_call(self.run_worker, directory, code, cancelled=cancelled)
                try:
                    connection, _ = listener.accept()
                    with connection:
                        # The worker announced more output than the head and tail can hold.
                        self.assertTrue(processed.wait(5))
                        self.assertTrue(log.is_file() and log.stat().st_size > 4 * 65536)
                        self.assertTrue(recorded.wait(5))
                finally:
                    cancelled.set()
                result = future.result(timeout=30)
                self.assertEqual((result["state"], result["reason"]), ("cancelled", "cancelled"))
                with self.assertRaises(ProcessLookupError):
                    os.kill(started[0].pid, 0)
            parts = re.split(rb"\n\[worker\.log: \d+ bytes omitted\]\n", log.read_bytes())
            self.assertEqual(len(parts), 2)
            for part in parts:
                self.assertEqual(part, b"x" * len(part))
                self.assertLessEqual(len(part), self.PART)

    def test_a_log_that_cannot_be_written_never_blocks_the_worker(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "worker.log").mkdir()
            code = "import sys; sys.stdout.buffer.write(b'x' * (2 * 1024 * 1024)); sys.exit(0)"
            result = self.run_worker(directory, code, seconds=30)
            self.assertEqual(result, {"state": "completed", "exit_code": 0, "reason": None})

    def test_a_pipe_held_outside_the_stopped_group_ends_the_run_with_a_diagnostic(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with (
                observe_log_join(drain=True) as offers,
                detached_log_holder(directory) as holder,
                record_workers(),
            ):
                code, listener = holder
                with self.assertLogs("scripts.operator_process", logging.ERROR) as logs:
                    run = start_call(self.run_worker, directory, code)
                    connection, _ = listener.accept()
                    with connection:
                        result = run.result(timeout=30)
                        self.assertFalse(select.select([connection], [], [], 0)[0])
                self.assertEqual(offers, [10])
                self.assertEqual(result, {"state": "completed", "exit_code": 0, "reason": None})
                self.assertEqual(
                    [json.loads(line.split(":", 2)[2])["event"] for line in logs.output],
                    ["worker_log_open"],
                )

    def test_a_log_that_cannot_be_written_is_diagnosed_by_its_error_type(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "worker.log").mkdir()
            with self.assertLogs("scripts.operator_process", logging.ERROR) as logs:
                self.run_worker(directory, "print('x')", seconds=30)
            records = [json.loads(line.split(":", 2)[2]) for line in logs.output]
            self.assertEqual(
                [(r["event"], r["errorType"]) for r in records],
                [("worker_log_failed", "FileExistsError")],
            )

    def test_the_log_holds_the_output_so_far_while_the_worker_still_runs(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            log = directory / "worker.log"
            marker = b"MARKER\n"
            with (
                worker_connection() as listener,
                observe_log_copy(len(marker)) as processed,
                record_workers(),
            ):
                code = f"{connect_to(listener)}print('MARKER', flush=True); ready.recv(1)"
                future = start_call(self.run_worker, directory, code)
                connection, _ = listener.accept()
                with connection:
                    self.assertTrue(processed.wait(5), "The copier did not process the marker")
                    self.assertFalse(future.done())
                    self.assertEqual(log.read_bytes(), marker)
                result = future.result(timeout=30)
            self.assertEqual(result["state"], "completed")


def _open_descriptors():
    return set(os.listdir("/dev/fd"))


class DescriptorHygieneTest(unittest.TestCase):
    def run_worker(self, directory, command):
        return run_owned(
            command,
            directory=directory,
            environment=clean_environment(directory),
            seconds=30,
            cancelled=threading.Event(),
        )

    def test_a_run_leaves_no_descriptor_open_whether_or_not_the_worker_starts(self):
        for name, command in (
            ("finished", [sys.executable, "-c", "print('x')"]),
            ("missing", ["/nonexistent/worker"]),
        ):
            with self.subTest(name), TemporaryDirectory() as temporary:
                directory = Path(temporary)
                before = _open_descriptors()
                if name == "missing":
                    with self.assertRaises(FileNotFoundError):
                        self.run_worker(directory, command)
                else:
                    self.assertEqual(self.run_worker(directory, command)["state"], "completed")
                self.assertEqual(_open_descriptors(), before)

    def test_a_terminal_worker_does_not_mask_copier_startup_failure(self):
        worker: list[int] = []

        def fail_copier(source: int, _log: Path) -> None:
            self.assertTrue(select.select([source], [], [], 5)[0])
            worker.append(int(os.read(source, 64)))
            raise RuntimeError("copier could not start")

        with TemporaryDirectory() as temporary:
            before = _open_descriptors()
            command = [sys.executable, "-c", "import os; print(os.getpid(), flush=True)"]
            try:
                with (
                    patch("scripts.operator_process._LogCopy", side_effect=fail_copier),
                    stop_at_terminal_term(lambda: worker[0], lambda: None, inject=True),
                    self.assertRaisesRegex(RuntimeError, "copier could not start"),
                ):
                    self.run_worker(Path(temporary), command)
                with self.assertRaises(ChildProcessError):
                    os.waitid(os.P_PID, worker[0], OBSERVE_EXIT)
                self.assertEqual(_open_descriptors(), before)
            finally:
                for pid in worker:
                    reap_test_worker(pid)

    def test_a_copier_that_cannot_start_leaves_neither_worker_nor_descriptor(self):
        real_start = threading.Thread.start
        started = []

        def start(thread):
            if thread.name == "validation-worker-log":
                raise RuntimeError("can't start new thread")
            real_start(thread)

        class Recording(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                started.append(self)

        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            before = _open_descriptors()
            try:
                with (
                    patch.object(threading.Thread, "start", start),
                    patch("scripts.operator_process.Popen", Recording),
                    self.assertRaisesRegex(RuntimeError, "can't start new thread"),
                ):
                    self.run_worker(directory, [sys.executable, "-c", WAIT_IN_CHILD])
                self.assertEqual(_open_descriptors(), before)
                self.assertEqual(len(started), 1)
                # Reaped by the cleanup: a worker still running has no return code.
                self.assertIsNotNone(started[0].returncode)
            finally:
                for process in started:
                    process.kill()
                    process.wait(timeout=5)

    def test_the_copier_thread_never_keeps_an_exited_interpreter_alive(self):
        # A holder in another session keeps the pipe open past the run; the interpreter that
        # called run_owned must still exit.
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with detached_log_holder(directory) as holder, worker_connection() as listener:
                worker, holder_listener = holder
                offers_file = directory / "join-offers.json"
                driver = (
                    "import json,sys,threading; from pathlib import Path\n"
                    "from scripts.operator_process import run_owned\n"
                    "from scripts.operator_worker import clean_environment\n"
                    "from test_operator_process import observe_log_join\n"
                    f"d = Path({str(directory)!r})\n"
                    "with observe_log_join() as offers:\n"
                    f"    r = run_owned([sys.executable, '-c', {worker!r}], directory=d,\n"
                    "        environment=clean_environment(d), seconds=30, "
                    "cancelled=threading.Event())\n"
                    f"Path({str(offers_file)!r}).write_text(json.dumps(offers))\n"
                    "print(r['state'], flush=True)\n"
                    f"{connect_to(listener)}ready.close()\n"
                )
                self.assert_driver_exits(
                    root, directory, driver, listener, holder_listener, offers_file
                )

    def assert_driver_exits(self, root, directory, driver, listener, holder_listener, offers_file):
        process = subprocess.Popen(  # noqa: S603 - a fixed driver of this test
            [sys.executable, "-c", driver],
            cwd=root,
            env=clean_environment(directory)
            | {"PYTHONPATH": os.pathsep.join(map(str, (root, root / "tests")))},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            listener.settimeout(30)
            connection, _ = listener.accept()
            connection.close()
            self.assertEqual(json.loads(offers_file.read_text()), [10])
            # The driver has returned from run_owned. The holder remains live throughout
            # this observation, so only interpreter shutdown can produce a return code.
            holder, _ = holder_listener.accept()
            with holder:
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=10)
                self.assertFalse(select.select([holder], [], [], 0)[0], "The log holder exited")
            self.assertEqual(process.returncode, 0, "The copier kept the interpreter alive")
            output, _ = process.communicate(timeout=5)
            self.assertEqual(output.strip(), b"completed")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdout.close()
            process.stderr.close()
