"""Run advisory commands in an owned session and retain execution and cleanup failures."""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import current_thread, main_thread
from time import monotonic, sleep
from types import FrameType

from scripts.processes import OBSERVE_INTERVAL, STOP_SECONDS, reap_owned, stop
from scripts.processes import OwnedGroup as _Owner
from scripts.processes import observe_exit as _observe
from scripts.processes import signal_owned as _signal_owned
from scripts.processes import terminal_group as _terminal_group


@dataclass(slots=True)
class _Cancellation:
    requested: KeyboardInterrupt | None = None


def _wait_exit(
    pid: int, deadline: float, cancel: Callable[[], KeyboardInterrupt | None] | None = None
) -> int | None:
    while True:
        if cancel is not None and (interruption := cancel()) is not None:
            raise interruption
        status = _observe(pid)
        if status is not None or monotonic() >= deadline:
            return status
        sleep(min(OBSERVE_INTERVAL, max(0, deadline - monotonic())))


def _grace_complete(owner: _Owner, deadline: float, grace: float) -> bool:
    while monotonic() < grace:
        if _terminal_group(owner, deadline):
            return True
        sleep(min(OBSERVE_INTERVAL, max(0, grace - monotonic())))
    return False


def _kill_owned(owner: _Owner, deadline: float) -> None:
    if _signal_owned(owner, signal.SIGKILL, deadline) and _wait_exit(owner.pid, deadline) is None:
        raise TimeoutError("Owned child survived final SIGKILL")


def _cleanup_group(owner: _Owner, deadline: float, grace_seconds: float) -> None:
    # Denied TERM is not permission to escalate; only successful TERM opens grace.
    if not _signal_owned(owner, signal.SIGTERM, deadline):
        return
    grace = min(deadline, monotonic() + grace_seconds)
    try:
        terminal = _grace_complete(owner, deadline, grace)
    except (OSError, ValueError, subprocess.SubprocessError) as inspection:
        # Inspection cannot shorten grace or forfeit cleanup of the anchored group.
        try:
            while monotonic() < grace:
                sleep(min(OBSERVE_INTERVAL, max(0, grace - monotonic())))
            _kill_owned(owner, deadline)
        except BaseException as final:  # noqa: BLE001 - retain both original cleanup failures
            raise BaseExceptionGroup(
                "Owned inspection and final cleanup failed", [inspection, final]
            ) from None
        raise
    if not terminal:
        _kill_owned(owner, deadline)


def _finish_owned(process: subprocess.Popen[bytes], owner: _Owner) -> None:
    deadline = monotonic() + 2 * STOP_SECONDS
    failure = None
    try:
        _cleanup_group(owner, deadline, STOP_SECONDS)
    except BaseException as error:  # noqa: BLE001 - retain cleanup failure through actual-parent reap
        failure = error
    reap_owned(process, deadline, failure)


@contextmanager
def runner_termination() -> Iterator[_Cancellation]:
    cancellation = _Cancellation()
    if current_thread() is not main_thread():
        yield cancellation
        return
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def defer(_signum: int, _frame: FrameType | None) -> None:
        # Resource acquisition and cleanup must not unwind asynchronously.
        if cancellation.requested is None:
            cancellation.requested = KeyboardInterrupt()

    failures: list[BaseException] = []
    try:
        for sig in previous:
            signal.signal(sig, defer)
        yield cancellation
    except BaseException as error:  # noqa: BLE001 - retain original failure through handler restoration
        failures.append(error)
    finally:
        for sig, disposition in previous.items():
            try:
                signal.signal(sig, disposition)
            except BaseException as error:  # noqa: BLE001 - attempt both restores and retain each failure
                failures.append(error)
    _raise_cancelled_failure(failures, cancellation.requested)


def _raise_cancelled_failure(
    failures: list[BaseException], interruption: KeyboardInterrupt | None
) -> None:
    if interruption is not None and not any(
        _contains_exception(error, interruption) for error in failures
    ):
        failures.append(interruption)
    if len(failures) == 1:
        raise failures[0]
    if failures:
        raise BaseExceptionGroup("Runner scope failed", failures) from None


def _contains_exception(error: BaseException, target: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return any(_contains_exception(nested, target) for nested in error.exceptions)
    return error is target


def _finish_process(process: subprocess.Popen[bytes] | None, owner: _Owner | None) -> None:
    if process is None:
        return
    if owner is None:
        stop(process)  # Broken launch: only the direct child belongs to us.
    else:
        _finish_owned(process, owner)


def _cleanup_process(
    process: subprocess.Popen[bytes] | None, owner: _Owner | None, failure: BaseException | None
) -> None:
    try:
        _finish_process(process, owner)
    except BaseException as cleanup:
        if failure is not None:
            raise BaseExceptionGroup(
                "Runner and owned cleanup failed", [failure, cleanup]
            ) from None
        raise
    if failure is not None:
        raise failure


def program(
    command: list[str], cwd: Path, env: dict[str, str], timeout: float, log: Path
) -> int | None:
    """Return the owned leader's exit code, or None after a timeout and cleanup."""
    with runner_termination() as cancellation, log.open("wb") as stream:
        process = None
        owner = None
        failure = None
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed Python executable and argument arrays
                command,
                cwd=cwd,
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            if (os.getpgid(process.pid), os.getsid(process.pid)) != (process.pid, process.pid):
                raise ValueError(f"Child {process.pid} does not own its process group/session")
            owner = _Owner(process.pid, os.geteuid(), os.getuid())
            # Only execution checks the latch; final KILL waits never cancel.
            status = _wait_exit(process.pid, monotonic() + timeout, lambda: cancellation.requested)
        except BaseException as error:  # noqa: BLE001 - preserve cancellation while cleanup runs
            failure = error
            status = None
        _cleanup_process(process, owner, failure)
        return status
