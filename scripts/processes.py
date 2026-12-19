"""Process helpers shared by the scripts: reaping, bounded waits, SIGTERM and log tails."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum, auto
from time import monotonic
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import BinaryIO

STOP_SECONDS = 10
SERVER_LOG_TAIL_BYTES = 64 * 1024
# ps is diagnostic, never allowed to consume the whole remaining cleanup budget.
INSPECTION_SECONDS = 1.0
# Responsive cancellation without busy-waiting; remeasure for much larger worker counts.
OBSERVE_INTERVAL = 0.01


@dataclass(frozen=True, slots=True)
class OwnedGroup:
    pid: int
    uid: int
    ruid: int


class StopConfirmation(Enum):
    NO_DENIAL = auto()
    GROUP_SIGNAL_DENIED = auto()


@dataclass(slots=True)
class StopObservation:
    """Record a propagated denial without changing the signal or reap outcome."""

    confirmation: StopConfirmation = StopConfirmation.NO_DENIAL


@dataclass(frozen=True, slots=True)
class _Member:
    pid: int
    ppid: int
    pgid: int
    sid: int | None
    uid: int
    ruid: int
    state: str


def observe_exit(pid: int) -> int | None:
    """Observe without consuming the PID/PGID anchor or losing signal status."""
    row = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    if row is None:
        return None
    return row.si_status if row.si_code == os.CLD_EXITED else -row.si_status


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Owned process cleanup deadline exhausted")
    return remaining


def _member(line: str, *, linux: bool) -> _Member:
    fields = line.split()
    if len(fields) != (7 if linux else 6):
        raise ValueError(f"Incomplete owned-group process row: {line!r}")
    numbers = fields[:-1]
    if not all(value.isascii() and value.isdecimal() for value in numbers):
        raise ValueError(f"Invalid owned-group process identity: {line!r}")
    pid, ppid, pgid = map(int, numbers[:3])
    uid, ruid = map(int, numbers[-2:])
    sid = int(numbers[3]) if linux else None
    return _Member(pid, ppid, pgid, sid, uid, ruid, fields[-1])


def _inspection_command(pid: int) -> tuple[list[str], bool]:
    linux = sys.platform.startswith("linux")
    if sys.platform != "darwin" and not linux:
        raise ValueError("Owned-group inspection requires Darwin or Linux ps")
    fields = "pid=,ppid=,pgid=," + ("sid=," if linux else "") + "uid=,ruid=,state="
    return ["/bin/ps", "-s" if linux else "-g", str(pid), "-o", fields], linux


def _group_snapshot(owner: OwnedGroup, deadline: float) -> list[_Member]:
    command, linux = _inspection_command(owner.pid)
    # Darwin uid is effective (ps(1)); Linux uid aliases euid (procps ps(1)).
    # LC_ALL stabilizes numeric output; COMMAND_MODE excludes Darwin legacy -g.
    result = subprocess.run(  # noqa: S603 - fixed read-only ps, original owned identity only
        command,
        capture_output=True,
        text=True,
        timeout=min(INSPECTION_SECONDS, _remaining(deadline)),
        check=True,
        env={**os.environ, "LC_ALL": "C", "COMMAND_MODE": "unix2003"},
    )
    _remaining(deadline)
    if result.stderr or not result.stdout.endswith("\n"):
        raise ValueError("Owned-group inspection has stderr or incomplete output")
    rows = [_member(line, linux=linux) for line in result.stdout.splitlines()]
    if linux:
        rows = [row for row in rows if row.pgid == owner.pid]
    return rows


def _validate_anchor(rows: list[_Member], owner: OwnedGroup) -> None:
    anchors = [row for row in rows if row.pid == owner.pid]
    if len(anchors) != 1 or anchors[0].ppid != os.getpid():
        raise ChildProcessError(f"Missing owned-group anchor {owner.pid}")
    if len({row.pid for row in rows}) != len(rows):
        raise ValueError("Duplicate owned-group process identities")


def terminal_group(owner: OwnedGroup, deadline: float) -> bool:
    # A live anchor proves nonterminal state without spawning ps every 10ms.
    # Only early leader exit needs a snapshot to distinguish live descendants.
    if observe_exit(owner.pid) is None:
        return False
    rows = _group_snapshot(owner, deadline)
    _validate_anchor(rows, owner)
    return all(_terminal_member(row, owner) for row in rows)


def _terminal_member(row: _Member, owner: OwnedGroup) -> bool:
    # An unreaped session leader reserves PID/PGID; POSIX groups cannot cross
    # sessions. Darwin zombie SID is unavailable, so the exact anchored PGID
    # binds membership. ps is non-atomic: this proves only that signals may stop,
    # never durable containment or that every descendant has been reaped.
    # ps appends modifier flags (N niced, + foreground) after the state letter.
    return (
        (row.pgid, row.uid, row.ruid) == (owner.pid, owner.uid, owner.ruid)
        and row.sid in (None, owner.pid)
        and row.state[:1] == "Z"
    )


def signal_owned(
    owner: OwnedGroup,
    sig: signal.Signals,
    deadline: float,
    *,
    observation: StopObservation | None = None,
) -> bool:
    """Signal the anchored group; return false only for a proven zombie-only denial."""
    observe_exit(owner.pid)
    _remaining(deadline)
    try:
        os.killpg(owner.pid, sig)
    except PermissionError as denial:
        inspection_failure = None
        try:
            if terminal_group(owner, deadline):
                return False  # A proven zombie-only group has stopped.
        except (OSError, ValueError, subprocess.SubprocessError) as inspection:
            inspection_failure = inspection
        if observation is not None:
            observation.confirmation = StopConfirmation.GROUP_SIGNAL_DENIED
        if inspection_failure is not None:
            raise denial from inspection_failure
        raise
    return True


def reap_owned(
    process: subprocess.Popen[bytes], deadline: float, failure: BaseException | None
) -> None:
    try:
        # The sole consuming operation: no Popen poll/send_signal before here.
        process.wait(timeout=max(0, deadline - monotonic()))
    except BaseException as reap_error:
        if failure is not None:
            raise BaseExceptionGroup(
                "Owned cleanup and reap failed", [failure, reap_error]
            ) from None
        raise
    if failure is not None:
        raise failure


def print_server_log_tail(log: Path) -> None:
    """Print the end of an owned server's log to stderr, so that a failed run says why."""
    try:
        with log.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - SERVER_LOG_TAIL_BYTES))
            tail = stream.read()
    except FileNotFoundError:
        return  # the server never started, so it has nothing to say
    sys.stderr.write(f"Owned server log, last {SERVER_LOG_TAIL_BYTES} bytes:\n")
    sys.stderr.write(tail.decode("utf-8", "replace"))


def _send(process: subprocess.Popen[bytes], sig: signal.Signals, *, group: bool) -> None:
    if group:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, sig)
    else:
        process.send_signal(sig)


def stop(process: subprocess.Popen[bytes], *, group: bool = False) -> None:
    """Terminate, wait, then kill and reap `process`; with `group` its whole process group,
    which the process must lead.

    The plain path returns at once for a process that has finished. With `group` the sequence
    always ends with a SIGKILL sweep of the group, even when the leader has already exited.
    """

    # The same terminate, wait, kill sequence as OwnedServer.stop in nci_sip_acceptance, kept
    # twice because that package must not import scripts.

    if not group and process.poll() is not None:
        return
    _send(process, signal.SIGTERM, group=group)
    try:
        process.wait(timeout=STOP_SECONDS)
    except subprocess.TimeoutExpired:
        _send(process, signal.SIGKILL, group=group)
        process.wait(timeout=STOP_SECONDS)
    if group:
        # A group leader can exit while an owned descendant ignores graceful termination.
        _send(process, signal.SIGKILL, group=True)


def _term_then_wait(
    owner: OwnedGroup, deadline: float, observation: StopObservation | None
) -> bool:
    with suppress(ProcessLookupError):
        if not signal_owned(owner, signal.SIGTERM, deadline, observation=observation):
            return False  # A denied TERM already proved there are no live group members.
    wait_until(lambda: observe_exit(owner.pid) is not None, STOP_SECONDS, interval=OBSERVE_INTERVAL)
    return True


def stop_owned_group(
    process: subprocess.Popen[bytes],
    lifeline_writer: BinaryIO,
    *,
    observation: StopObservation | None = None,
) -> None:
    """Stop a group launched in its own session before reaping its direct-child leader."""
    owner = OwnedGroup(process.pid, os.geteuid(), os.getuid())
    deadline = monotonic() + 2 * STOP_SECONDS
    failure = None
    close_failure = None
    try:
        if _term_then_wait(owner, deadline, observation):
            # A delayed grace cannot spend the anchored KILL/reap phase's budget.
            deadline = monotonic() + STOP_SECONDS
            with suppress(ProcessLookupError):
                signal_owned(owner, signal.SIGKILL, deadline, observation=observation)
    except BaseException as error:  # noqa: BLE001 - attempt reap without dropping the signal failure
        failure = error
        # No more parent group signals: let the worker's watcher act before we wait.
        try:
            lifeline_writer.close()
        except OSError as close_error:
            failure = close_failure = BaseExceptionGroup(
                "Owned cleanup and lifeline close failed", [error, close_error]
            )
    try:
        reap_owned(process, deadline, failure)
    except ExceptionGroup as errors:
        # The operator already treats a denied worker signal as a job failure.
        match errors.exceptions:
            case (PermissionError(), OSError()) if errors is close_failure:
                # Only a successful wait re-raises the original group unchanged.
                raise PermissionError(
                    "Owned group signal denied; lifeline close failed"
                ) from errors
            case (PermissionError() as denial, subprocess.TimeoutExpired()) if denial is failure:
                raise PermissionError("Owned group signal denied; reap timed out") from errors
        raise


def wait_until(predicate: Callable[[], bool], seconds: float, *, interval: float) -> bool:
    """True once `predicate` holds, tried every `interval` seconds; False when `seconds` pass
    first. An exception of the predicate propagates."""

    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)
    return True


def _interrupt(_signum: int, _frame: Any) -> None:
    # The first SIGTERM starts stack unwinding. A supervisor can forward the same signal again;
    # do not let that second delivery interrupt owned cleanup already in progress.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt


def exit_on_sigterm() -> None:
    """Make SIGTERM unwind the stack as Ctrl-C does, so owned processes and temporary
    directories are cleaned up on a CI cancellation too."""

    signal.signal(signal.SIGTERM, _interrupt)
