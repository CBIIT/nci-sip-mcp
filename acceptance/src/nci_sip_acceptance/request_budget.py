"""Explicit atomic accounting; callers own children, transport and private evidence custody."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NoReturn, NotRequired, Self, TypedDict, get_args

from nci_sip_acceptance import request_failure
from nci_sip_acceptance.request_authorization import (
    MAX_COUNTER,
    Authorization,
    Limits,
    ReleaseTarget,
    RequestGrant,
    RunDescriptor,
)
from nci_sip_acceptance.request_failure import (
    FailureDetail,
    ObservationToken,
    begin_observation,
    capture_detail,
    end_observation,
)
from nci_sip_acceptance.request_failure import (
    failure_detail as _failure_detail,
)
from nci_sip_acceptance.request_failure import (
    validated_detail as _validated_detail,
)
from nci_sip_acceptance.request_summary import read_summary
from nci_sip_mcp.errors import RequestPolicyError
from nci_sip_mcp.request_policy import TransportStart
from nci_sip_mcp.validation import PolicyReason

if TYPE_CHECKING:
    from nci_sip_mcp.release import ReleaseContext

# Give contending ledger operations room to finish: 0.1 s was too short for the CI
# SQLITE_BUSY refusals at write begin (PR #643) and first read (PR #677). Use the
# smallest whole multi-second wait; neither trace measured lock hold time or shows
# 2.0 s is sufficient. A heartbeat starting one PULSE_SECONDS after its last update
# has roughly STALE_SECONDS minus PULSE_SECONDS left before the freshness check can
# refuse it, so only waits within that margin can help it. Measure lock waits and
# heartbeat age on loaded CI before changing the cap. The SQLite busy timeout is
# not a transaction or wall-clock deadline. #986 keeps this wait: a heartbeat busy
# behind a live receipt writer can miss one pulse without closing fresh admission.
BUSY_SECONDS = 2.0
type LedgerState = Literal["created", "open", "closed", "failed"]
LEDGER_VERSION = 2
# #771 CI48005037741: at declared 256-request/4-participant load, a valid 1.032 s
# writer wait outlasted the old 2 s freshness window after the observer's 1 s sleep.
# Budget 2 s previous commit contention + 1 s pulse + 2 s next writer acquisition,
# plus 1 s handling margin (observed commit durations reached 0.342 s). Busy waits are not
# wall deadlines: an older/future heartbeat still fails closed. Re-measure this sum
# when BUSY_SECONDS, request_supervision.PULSE_SECONDS or supported load changes.
STALE_SECONDS = 6.0
STATES: dict[str, LedgerState] = {value: value for value in get_args(LedgerState.__value__)}
REASONS: dict[str, PolicyReason] = {value: value for value in get_args(PolicyReason.__value__)}
# Preserve the existing vocabulary export; request_failure owns the one table.
SQLITE_NAMES = request_failure.SQLITE_NAMES


# Where a connection refusal was caught: before `sqlite3.connect`, before BEGIN, inside the
# identity check, inside the caller's body, after the body returned (the transaction exit
# commits or rolls back), or not attributable because the exit may have replaced the body's error.
Stage = Literal["connect", "begin", "identity", "body", "transaction-exit", "unknown"]

# A refusal is rare: the retained evidence shows one to three per run. Eight leaves margin and
# bounds memory; re-measure when a run retains more. Overflow is counted, never silent.
MAX_IMMEDIATE_REFUSALS = 8


class ImmediateRefusal(TypedDict):
    """The exception caught at the connection boundary, apart from the shared first failure."""

    stage: Stage
    write: bool
    caught: FailureDetail
    # The timeout passed to SQLite; 0 when the clock was unreadable or the deadline had passed.
    timeout_s: NotRequired[float]
    # From the start read to after the closure attempt, so it includes that attempt.
    elapsed_with_closure_s: NotRequired[float]
    # The caught exception's own `__context__`, one level only.
    context: NotRequired[FailureDetail]
    # The innermost function of this module on the traceback.
    raised_in: NotRequired[str]


class ImmediateRefusals(TypedDict):
    records: list[ImmediateRefusal]
    dropped: int


_MODULE_FILE = __file__


def _raised_in(error: BaseException) -> str | None:
    site = None
    frame = error.__traceback__
    while frame is not None:
        if frame.tb_frame.f_code.co_filename == _MODULE_FILE:
            site = frame.tb_frame.f_code.co_name
        frame = frame.tb_next
    return site


def _stage_of(stage: Stage, error: BaseException) -> Stage:
    # The transaction exit may have replaced the body's error, which then survives as context.
    if stage == "body" and isinstance(error, sqlite3.Error | OSError) and error.__context__:
        return "unknown"
    return stage


def _clock() -> float:
    try:
        now = time.monotonic()
    except OSError:
        raise RequestPolicyError("accounting") from None
    if type(now) is not float or not math.isfinite(now):
        raise RequestPolicyError("accounting") from None
    return now


def _participant(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value) is None:
        raise RequestPolicyError("authorization")


def _authorization(value: Authorization) -> None:
    if type(value) is not Authorization:
        raise RequestPolicyError("authorization")


@dataclass(frozen=True, slots=True)
class LedgerSnapshot:
    run_id: str
    policy_sha256: str
    state: LedgerState
    logical: int
    attempts: int
    reserved_body_bytes: int
    transport_entries: int
    consumed_body_bytes: int
    active: int
    peak_active: int
    pending_receipts: int
    observation_complete: bool
    failure: PolicyReason | None


def _same_binding(stored: object, expected: bytes) -> bool:
    # Preserve malformed-storage normalization through the connection boundary;
    # a valid byte digest that disagrees is an authorization mismatch instead.
    if not isinstance(stored, bytes):
        raise TypeError("Private binding is not bytes")
    return stored == expected


class _MissedPulseError(Exception):
    """The heartbeat transaction encountered SQLite BUSY; it did not commit."""


class ControlledRun:
    def __init__(self, descriptor: RunDescriptor, authorization: Authorization, participant: str):
        _authorization(authorization)
        if type(descriptor) is not RunDescriptor:
            raise RequestPolicyError("authorization")
        _participant(participant)
        self.descriptor, self.authorization, self.participant = (
            descriptor,
            authorization,
            participant,
        )
        self.directory = descriptor.directory
        self.started = _clock()
        if not math.isfinite(self.started + authorization.limits.seconds):
            raise RequestPolicyError("accounting") from None
        self._owner = False
        # Only used when a pulse cannot read the ledger. Admissions always read the
        # committed row, and neither a failed commit nor a missed pulse advances this.
        self._last_heartbeat: float | None = None
        self._local_failure: dict[
            str, tuple[PolicyReason, BaseException | None, FailureDetail]
        ] = {}
        self._marker_failure: BaseException | None = None
        self._refusals: list[ImmediateRefusal] = []
        self._refusals_dropped = 0
        self._refusals_lock = threading.Lock()

    @classmethod
    def create(cls, authorization: Authorization, owned_directory: Path) -> Self:
        _authorization(authorization)
        if not isinstance(owned_directory, Path):
            raise RequestPolicyError("authorization")
        try:
            directory = owned_directory.resolve() / uuid.uuid4().hex
            directory.mkdir(mode=0o700, parents=True)
            descriptor = RunDescriptor(directory.name, authorization.policy_sha256, directory)
            run = cls(descriptor, authorization, "controller")
            run._owner = True
            run._initialize()
            return run
        except OSError, sqlite3.Error, OverflowError, ValueError:
            raise RequestPolicyError("accounting") from None

    def _binding(self, started: float, supervised: int = 0) -> bytes:
        # Bind the recorded monotonic origin as well as the complete private authorization.
        identity = json.dumps(
            [self.descriptor.run_id, started, supervised], separators=(",", ":")
        ).encode()
        return hashlib.sha256(self.authorization._binding() + identity).digest()

    def _initialize(self) -> None:
        with closing(sqlite3.connect(self.directory / "ledger.sqlite")) as connection, connection:
            connection.execute(f"PRAGMA user_version={LEDGER_VERSION}")
            connection.executescript("""
                CREATE TABLE run (
                    id TEXT, policy TEXT, binding BLOB, started REAL, state TEXT,
                    logical INTEGER, attempts INTEGER, active INTEGER, peak INTEGER,
                    reserved INTEGER, consumed INTEGER, entered INTEGER
                ) STRICT;
                CREATE TABLE workers (name TEXT PRIMARY KEY) STRICT;
                CREATE TABLE release_bindings (
                    terminology TEXT, channel TEXT, version TEXT, pinned TEXT, binding BLOB,
                    PRIMARY KEY (terminology, channel)
                ) STRICT;
                CREATE TABLE supervision (enabled INTEGER, heartbeat REAL) STRICT;
                INSERT INTO supervision VALUES (0, NULL);
                CREATE TABLE requests (
                    id TEXT PRIMARY KEY, participant TEXT, attempts INTEGER
                ) STRICT;
                CREATE TABLE leases (
                    id TEXT PRIMARY KEY, request TEXT, participant TEXT,
                    allowance INTEGER, consumed INTEGER, pending INTEGER, entered INTEGER,
                    retired INTEGER, entry_pending INTEGER
                ) STRICT;
            """)
            connection.execute(
                "INSERT INTO run VALUES (?,?,?,?, 'created',0,0,0,0,0,0,0)",
                (
                    self.descriptor.run_id,
                    self.descriptor.policy_sha256,
                    self._binding(self.started),
                    self.started,
                ),
            )
            connection.execute("INSERT INTO workers VALUES (?)", (self.participant,))
            for terminology, channel in self._release_keys():
                connection.execute(
                    "INSERT INTO release_bindings VALUES (?,?,NULL,NULL,?)",
                    (
                        terminology,
                        channel,
                        self._release_binding((terminology, channel, None, None)),
                    ),
                )
        os.chmod(self.directory / "ledger.sqlite", 0o600)

    @classmethod
    def attach(
        cls, descriptor: RunDescriptor, authorization: Authorization, *, participant: str
    ) -> Self:
        if participant == "controller":
            raise RequestPolicyError("authorization")
        run = cls(descriptor, authorization, participant)
        with run._connection() as connection:
            run._guard(connection)
        return run

    def _identity(self, connection: sqlite3.Connection) -> None:
        # Attachments never upgrade a private ledger created with an older entry contract.
        if connection.execute("PRAGMA user_version").fetchone()[0] != LEDGER_VERSION:
            self._deny("accounting")
        connection.execute("SELECT entry_pending FROM leases LIMIT 0")
        rows = connection.execute("SELECT * FROM run LIMIT 2").fetchall()
        if len(rows) != 1:
            self._deny("accounting")
        row = rows[0]
        started = float(row["started"])
        if not math.isfinite(started + self.authorization.limits.seconds):
            self._deny("authorization")
        identity = (row["id"], row["policy"], self.descriptor.policy_sha256)
        expected = (
            self.descriptor.run_id,
            self.authorization.policy_sha256,
            self.authorization.policy_sha256,
        )
        if identity != expected:
            self._deny("authorization")
        supervised, _heartbeat = self._supervision(connection)
        if not _same_binding(row["binding"], self._binding(started, supervised)):
            self._deny("authorization")
        if (
            connection.execute(
                "SELECT name FROM workers WHERE name=?", (self.participant,)
            ).fetchone()
            is None
        ):
            self._deny("authorization")
        self.started = started
        self._verify_releases(connection)

    def _release_keys(self) -> set[tuple[str, str]]:
        return {
            (target.terminology, channel)
            for target in self.authorization.release_targets()
            for channel in target.channels
        }

    def _release_binding(self, fields: tuple[object, ...]) -> bytes:
        encoded = json.dumps(fields, separators=(",", ":"), allow_nan=False).encode()
        return hashlib.sha256(
            b"release-selection\0" + self._binding(self.started) + encoded
        ).digest()

    def _verify_releases(self, connection: sqlite3.Connection) -> None:
        expected = self._release_keys()
        if not expected:
            return
        rows = connection.execute("SELECT * FROM release_bindings").fetchall()
        if (
            len(rows) != len(expected)
            or {(row["terminology"], row["channel"]) for row in rows} != expected
        ):
            self._deny("authorization")
        for row in rows:
            fields = (row["terminology"], row["channel"], row["version"], row["pinned"])
            if not _same_binding(row["binding"], self._release_binding(fields)):
                self._deny("authorization")

    def _commit_release(self, selection: ReleaseContext) -> None:
        """The checked controller path supplies the real resolver's validated selection."""
        fields = (
            selection.terminology,
            selection.channel,
            selection.version,
            selection.pinned_terminology,
        )
        with self._connection() as connection:
            self._guard(connection)
            old = connection.execute(
                "SELECT version,pinned FROM release_bindings WHERE terminology=? AND channel=?",
                fields[:2],
            ).fetchone()
            if old["version"] is not None:
                if tuple(old) != fields[2:]:
                    self._deny("authorization")
                return
            connection.execute(
                "UPDATE release_bindings SET version=?,pinned=?,binding=? "
                "WHERE terminology=? AND channel=?",
                (*fields[2:], self._release_binding(fields), *fields[:2]),
            )

    def _require_release(
        self, connection: sqlite3.Connection, requirement: tuple[ReleaseTarget, str] | None
    ) -> None:
        if requirement is None:
            return
        target, pinned = requirement
        for channel in target.channels:
            row = connection.execute(
                "SELECT pinned FROM release_bindings WHERE terminology=? AND channel=?",
                (target.terminology, channel),
            ).fetchone()
            if row is not None and row["pinned"] == pinned:
                return
        self._deny("authorization")

    @contextmanager
    def _connection(
        self, *, write: bool = True, heartbeat: bool = False
    ) -> Iterator[sqlite3.Connection]:
        connection = None
        observation: ObservationToken = (self.directory, object())
        stage: Stage = "connect"
        began: float | None = None
        timeout: float | None = None
        try:
            try:
                began = _clock()
                remaining = self.started + self.authorization.limits.seconds - began
            except RequestPolicyError as error:
                # Close admission, but allow identity-valid receipts without waiting.
                self._mark_failed("accounting", cause=error)
                remaining = 0.0
            timeout = max(0, min(BUSY_SECONDS, remaining))
            connection = sqlite3.connect(
                (self.directory / "ledger.sqlite").as_uri() + "?mode=rw", uri=True, timeout=timeout
            )
            connection.row_factory = sqlite3.Row
            try:
                with connection:
                    stage = "begin"
                    connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    begin_observation(observation, self.participant)
                    stage = "identity"
                    self._identity(connection)
                    stage = "body"
                    yield connection
                    stage = "transaction-exit"
            finally:
                end_observation(observation)
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError) as error:
            self._refuse_connection(error, stage, write, timeout, began, heartbeat=heartbeat)
        finally:
            if connection is not None:
                connection.close()

    def _refuse_connection(
        self,
        error: BaseException,
        stage: Stage,
        write: bool,
        timeout: float | None,
        began: float | None,
        *,
        heartbeat: bool,
    ) -> NoReturn:
        # A failed initial clock read has already latched accounting. A subsequent
        # zero-wait BUSY must still raise so that the observer stops.
        if (
            heartbeat
            and began is not None
            and isinstance(error, sqlite3.OperationalError)
            and getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
        ):
            raise _MissedPulseError from None
        # Close first: the record is built only once the marker and detail are latched.
        try:
            self._deny("accounting", cause=error)
        except RequestPolicyError:
            self._remember_refusal(error, stage, write, timeout, began)
            raise

    def _remember_refusal(
        self,
        error: BaseException,
        stage: Stage,
        write: bool,
        timeout: float | None,
        began: float | None,
    ) -> None:
        try:
            record = self._immediate_record(error, stage, write, timeout, began)
        except Exception:  # noqa: BLE001 - a failed diagnostic must never replace the refusal; it is counted.
            record = None
        with self._refusals_lock:
            stored = False
            if record is not None and len(self._refusals) < MAX_IMMEDIATE_REFUSALS:
                with suppress(
                    Exception
                ):  # Storage is diagnostic too: a failure is counted as loss.
                    self._refusals.append(record)
                    stored = True
            if not stored:
                self._refusals_dropped += 1

    def _immediate_record(
        self,
        error: BaseException,
        stage: Stage,
        write: bool,
        timeout: float | None,
        began: float | None,
    ) -> ImmediateRefusal:
        record: ImmediateRefusal = {
            "stage": _stage_of(stage, error),
            "write": write,
            "caught": _failure_detail(error),
        }
        if timeout is not None:
            record["timeout_s"] = float(timeout)
        if began is not None:
            with suppress(RequestPolicyError):
                record["elapsed_with_closure_s"] = _clock() - began
        if error.__context__ is not None:
            record["context"] = _failure_detail(error.__context__)
        if (site := _raised_in(error)) is not None:
            record["raised_in"] = site
        return record

    def immediate_refusals(self) -> ImmediateRefusals:
        """The refusals caught by this instance's connection boundary, and how many were lost."""
        with self._refusals_lock:
            return {"records": list(self._refusals), "dropped": self._refusals_dropped}

    def _mark_failed(
        self,
        reason: PolicyReason,
        *,
        event: BaseException | None = None,
        cause: BaseException | None = None,
    ) -> None:
        # Latch the event and its diagnostic snapshot together; never check then assign.
        local_reason, local_event, detail = self._local_failure.setdefault(
            "first",
            (reason, event, capture_detail(reason, cause, self.directory, self.participant)),
        )
        try:
            with (self.directory / "failed").open("x") as stream:
                self._marker_failure = local_event
                stream.write(local_reason)
            self._write_detail(detail)
        except FileExistsError:
            # An existing marker already closes admission; do not replace it.
            pass
        except OSError:
            # This participant still refuses; inability to publish never authorizes traffic.
            raise RequestPolicyError("accounting") from None

    def _write_detail(self, detail: FailureDetail) -> None:
        # Diagnostic only, never read on a fail-closed path and never replacing the reason:
        # Closed own-code observations only; no message, exception class name or private path.
        encoded = json.dumps(detail)
        with suppress(OSError), (self.directory / "failed.detail").open("x") as stream:
            stream.write(encoded)

    def _deny(self, reason: PolicyReason, *, cause: BaseException | None = None) -> NoReturn:
        error = RequestPolicyError(reason)
        self._mark_failed(reason, event=error, cause=cause)
        raise error from None

    def failure_detail(self) -> FailureDetail | None:
        """The validated diagnostic beside the failed marker, or None when absent or unreadable."""
        try:
            return _validated_detail(json.loads((self.directory / "failed.detail").read_text()))
        except OSError, ValueError:
            return None

    def _count(self, value: object) -> int:
        if (
            not isinstance(value, int)  # Keep a distinct refusal origin for malformed storage.
            or isinstance(value, bool)
            or not 0 <= value <= MAX_COUNTER
        ):
            self._deny("accounting")
        return value

    def _failure(self) -> PolicyReason | None:
        return self._failure_record()[0]

    def _failure_record(self) -> tuple[PolicyReason | None, BaseException | None]:
        try:
            text = (self.directory / "failed").read_text()
        except FileNotFoundError:
            reason, event, _detail = self._local_failure.get("first", (None, None, None))
            return reason, event
        if text not in REASONS:
            self._deny("accounting")
        return REASONS[text], self._marker_failure

    def _guard(self, connection: sqlite3.Connection, delay: float = 0) -> float:
        try:
            now = _clock()
        except RequestPolicyError:
            self._deny("accounting")
        if self._failure() is not None:
            raise RequestPolicyError("closed")
        if connection.execute("SELECT state FROM run").fetchone()[0] != "open":
            self._deny("closed")
        if now + delay >= self.started + self.authorization.limits.seconds:
            self._deny("deadline")
        self._fresh(connection, now)
        return now

    def _supervision(self, connection: sqlite3.Connection) -> tuple[int, float | None]:
        rows = connection.execute("SELECT enabled,heartbeat FROM supervision LIMIT 2").fetchall()
        if len(rows) != 1:
            self._deny("accounting")
        enabled, heartbeat = rows[0]
        if type(enabled) is not int or enabled not in (0, 1):
            self._deny("accounting")
        return enabled, self._heartbeat_value(enabled, heartbeat)

    def _heartbeat_value(self, enabled: int, heartbeat: object) -> float | None:
        if not enabled:
            if heartbeat is not None:
                self._deny("accounting")
            return None
        if (
            type(heartbeat) is not float  # A fallback TypeError has a different diagnostic origin.
            or not math.isfinite(heartbeat)
        ):
            self._deny("accounting")
        return heartbeat

    def _fresh(self, connection: sqlite3.Connection, now: float) -> None:
        enabled, heartbeat = self._supervision(connection)
        if enabled and (heartbeat is None or not 0 <= now - heartbeat <= STALE_SECONDS):
            self._deny("accounting")

    def enable_supervision(self) -> None:
        with self._connection() as connection:
            enabled, _heartbeat = self._supervision(connection)
            state = connection.execute("SELECT state FROM run").fetchone()[0]
            if not self._owner or enabled or state != "created" or self._failure() is not None:
                self._deny("authorization")
            stamp = _clock()
            connection.execute("UPDATE supervision SET enabled=1,heartbeat=?", (stamp,))
            connection.execute("UPDATE run SET binding=?", (self._binding(self.started, 1),))
        self._last_heartbeat = stamp

    def heartbeat(self) -> None:
        try:
            with self._connection(heartbeat=self._owner) as connection:
                if not self._owner:
                    self._deny("authorization")
                state = connection.execute("SELECT state FROM run").fetchone()[0]
                if state in ("closed", "failed"):
                    raise RequestPolicyError("closed")
                self._guard(connection)
                enabled, _heartbeat = self._supervision(connection)
                if not enabled:
                    self._deny("authorization")
                stamp = _clock()
                connection.execute("UPDATE supervision SET heartbeat=?", (stamp,))
        except _MissedPulseError:
            self._check_missed_pulse()
        else:
            self._last_heartbeat = stamp

    def _check_missed_pulse(self) -> None:
        try:
            failure = self._failure()
        except (OSError, ValueError) as error:
            self._deny("accounting", cause=error)
        if failure is not None:
            raise RequestPolicyError("closed")
        try:
            now = _clock()
        except RequestPolicyError as error:
            self._deny("accounting", cause=error)
        if now >= self.started + self.authorization.limits.seconds:
            self._deny("deadline")
        stamp = self._last_heartbeat
        if stamp is None or not 0 <= now - stamp <= STALE_SECONDS:
            self._deny("accounting")

    def require_supervision_owner(self) -> None:
        if not self._owner:
            raise RequestPolicyError("authorization")
        with self._connection(write=False) as connection:
            enabled, _heartbeat = self._supervision(connection)
            state = connection.execute("SELECT state FROM run").fetchone()[0]
            if not enabled or state != "created" or self._failure() is not None:
                raise RequestPolicyError("authorization")
            self._fresh(connection, _clock())

    def open(self) -> None:
        with self._connection() as connection:
            if not self._owner or self._failure() is not None:
                self._deny("closed")
            self._initial_summary(connection)
            changed = connection.execute(
                "UPDATE run SET state='open' WHERE state='created'"
            ).rowcount
            if changed != 1:
                self._deny("closed")
            self._guard(connection)

    def _initial_summary(self, connection: sqlite3.Connection) -> None:
        enabled, _heartbeat = self._supervision(connection)
        if not enabled:
            return
        try:
            summary = read_summary(
                self.directory / "summary.json",
                run_id=self.descriptor.run_id,
                policy_sha256=self.descriptor.policy_sha256,
            )
        except RequestPolicyError:
            self._deny("accounting")
        if summary["state"] != "incomplete":
            self._deny("accounting")

    def close(self) -> None:
        with self._connection() as connection:
            if not self._owner:
                self._deny("authorization")
            connection.execute(
                "UPDATE run SET state=?", ("failed" if self._failure() else "closed",)
            )

    def authorize_participant(self, participant: str) -> None:
        _participant(participant)
        with self._connection() as connection:
            self._guard(connection)
            if not self._owner or participant == "controller":
                self._deny("authorization")
            connection.execute("INSERT INTO workers VALUES (?)", (participant,))

    def check_wait(self, delay_seconds: float) -> None:
        try:
            valid = isinstance(delay_seconds, (int, float)) and not isinstance(delay_seconds, bool)
            if not valid or not math.isfinite(delay_seconds) or delay_seconds < 0:
                self._deny("authorization")
            with self._connection(write=False) as connection:
                self._guard(connection, delay_seconds)
        except OverflowError:
            self._deny("authorization")

    def timeout(self, maximum: float) -> float:
        """Return a positive timeout under the verified run origin and current admission."""
        with self._connection(write=False) as connection:
            if type(maximum) not in (int, float):
                self._deny("authorization")
            try:
                seconds = float(maximum)
            except OverflowError:
                self._deny("authorization")
            if not math.isfinite(seconds) or seconds <= 0:
                self._deny("authorization")
            now = self._guard(connection)
            return min(seconds, self.started + self.authorization.limits.seconds - now)

    def refuse(self, reason: PolicyReason) -> NoReturn:
        """Close admission without replacing an earlier, more precise shared failure."""
        selected = REASONS.get(reason) if type(reason) is str else None
        with self._connection():
            self._deny(self._failure() or selected or "authorization")

    @contextmanager
    def logical(self, grant: RequestGrant) -> Iterator[LogicalRequest]:
        if type(grant) is not RequestGrant:
            self._deny("authorization")
        try:
            admitted, requirement = self.authorization._match(
                grant.method, grant.url, grant.headers, grant.body
            )
        except RequestPolicyError:
            self._deny("authorization")
        if admitted != grant:
            self._deny("authorization")
        request_id = uuid.uuid4().hex
        with self._connection() as connection:
            self._guard(connection)
            self._require_release(connection, requirement)
            if (
                connection.execute(
                    "UPDATE run SET logical=logical+1 WHERE logical<?",
                    (self.authorization.limits.logical,),
                ).rowcount
                != 1
            ):
                self._deny("logical_limit")
            connection.execute(
                "INSERT INTO requests VALUES (?,?,0)", (request_id, self.participant)
            )
        yield LogicalRequest(self, request_id)

    def snapshot(self) -> LedgerSnapshot:
        """Read one committed ledger state without acquiring a write reservation."""
        with self._connection(write=False) as connection:
            row = connection.execute("SELECT * FROM run").fetchone()
            state = STATES.get(row["state"])
            if state is None:
                self._deny("accounting")
            pending = self._count(
                connection.execute(
                    "SELECT count(*) FROM leases WHERE pending>0 OR entry_pending>0"
                ).fetchone()[0]
            )
            failure = self._failure()
            result = LedgerSnapshot(
                run_id=self.descriptor.run_id,
                policy_sha256=self.descriptor.policy_sha256,
                state="failed" if failure else state,
                logical=self._count(row["logical"]),
                attempts=self._count(row["attempts"]),
                reserved_body_bytes=self._count(row["reserved"]),
                transport_entries=self._count(row["entered"]),
                consumed_body_bytes=self._count(row["consumed"]),
                active=self._count(row["active"]),
                peak_active=self._count(row["peak"]),
                pending_receipts=pending,
                # Validation below rejects any pending receipt without an active lease.
                observation_complete=row["active"] == 0,
                failure=failure,
            )
            self._validate_snapshot(result)
            return result

    def _validate_snapshot(self, snapshot: LedgerSnapshot) -> None:
        limits = self.authorization.limits
        bounds = (
            snapshot.logical <= limits.logical,
            snapshot.attempts <= min(limits.attempts, snapshot.logical * limits.per_logical),
            snapshot.transport_entries <= snapshot.attempts,
            snapshot.consumed_body_bytes <= snapshot.reserved_body_bytes <= limits.total_bytes,
            snapshot.active <= snapshot.peak_active <= limits.concurrent,
            snapshot.peak_active <= snapshot.attempts,
            snapshot.pending_receipts <= snapshot.active,
        )
        if not all(bounds):
            self._deny("accounting")


class LogicalRequest:
    def __init__(self, run: ControlledRun, request_id: str) -> None:
        self.run, self.request_id = run, request_id

    @contextmanager
    def attempt(self, *, response_limit: int) -> Iterator[AttemptLease]:
        if type(response_limit) is not int or not 0 < response_limit <= MAX_COUNTER:
            self.run._deny("authorization")
        allowance = min(response_limit, self.run.authorization.limits.response_bytes) + 1
        lease_id = uuid.uuid4().hex
        with self.run._connection() as connection:
            self.run._guard(connection)
            self._reserve(connection, allowance)
            connection.execute(
                "INSERT INTO leases VALUES (?,?,?,?,0,0,0,0,0)",
                (lease_id, self.request_id, self.run.participant, allowance),
            )
        lease = AttemptLease(self.run, lease_id)
        try:
            yield lease
        finally:
            lease.release()

    def _reserve(self, connection: sqlite3.Connection, allowance: int) -> None:
        limits: Limits = self.run.authorization.limits
        if (
            connection.execute(
                "UPDATE requests SET attempts=attempts+1 "
                "WHERE id=? AND participant=? AND attempts<?",
                (self.request_id, self.run.participant, limits.per_logical),
            ).rowcount
            != 1
        ):
            self.run._deny("attempt_limit")
        if (
            connection.execute(
                "UPDATE run SET attempts=attempts+1 WHERE attempts<?", (limits.attempts,)
            ).rowcount
            != 1
        ):
            self.run._deny("attempt_limit")
        if (
            connection.execute(
                "UPDATE run SET active=active+1,peak=max(peak,active+1) WHERE active<?",
                (limits.concurrent,),
            ).rowcount
            != 1
        ):
            self.run._deny("concurrency_limit")
        # Subtraction avoids SQLite promoting an overflowing integer addition to REAL.
        if (
            connection.execute(
                "UPDATE run SET reserved=reserved+? WHERE reserved<=?",
                (allowance, limits.total_bytes - allowance),
            ).rowcount
            != 1
        ):
            self.run._deny("byte_limit")


class AttemptLease:
    def __init__(self, run: ControlledRun, lease_id: str) -> None:
        self.run, self.lease_id = run, lease_id

    def _row(self, connection: sqlite3.Connection, *, allow_retired: bool = False) -> sqlite3.Row:
        row = connection.execute(
            "SELECT id,request,participant,allowance,consumed,pending,entered,retired,"
            "entry_pending "
            "FROM leases WHERE id=? AND participant=?",
            (self.lease_id, self.run.participant),
        ).fetchone()
        if row is None:
            self.run._deny("accounting")  # Preserve the missing-lease refusal origin.
        if row["retired"] not in (0, 1) or (row["retired"] and not allow_retired):
            self.run._deny("accounting")
        if row["entry_pending"] not in (0, 1):
            self.run._deny("accounting")
        return row

    def transport[T](self, start: TransportStart, operation: Callable[[], T]) -> T:
        """Admit before core entry; retain uncertainty until the entry receipt commits."""
        prepared, invoked = False, False

        def admit() -> None:
            nonlocal prepared
            self._prepare_entry()
            prepared = True

        def perform() -> T:
            nonlocal invoked
            if not prepared or invoked:
                self.run._deny("accounting")
            invoked = True
            return operation()

        initiating: BaseException | None = None
        try:
            result = start.invoke(admit=admit, operation=perform)
            if not invoked:
                self.run._deny("accounting")
            return result
        except BaseException as error:
            initiating = error
            raise
        finally:
            try:
                self._settle_entry(invoked=invoked, start=start, event=initiating)
            except BaseException as cleanup:
                if initiating is not None:
                    raise BaseExceptionGroup(
                        "Controlled entry and receipt failed.", [initiating, cleanup]
                    ) from None
                raise

    def _prepare_entry(self) -> None:
        with self.run._connection() as connection:
            self.run._guard(connection)
            row = self._row(connection)
            if row["entered"] or row["entry_pending"] or row["pending"]:
                self.run._deny("accounting")
            connection.execute("UPDATE leases SET entry_pending=1 WHERE id=?", (self.lease_id,))

    def _settle_entry(
        self, *, invoked: bool, start: TransportStart, event: BaseException | None
    ) -> None:
        if invoked:
            self._receipt_entry()
        elif self._pending_entry():
            if start.refused_before_entry:
                self._abort_entry()
            else:
                reason: PolicyReason = (
                    event.reason if isinstance(event, RequestPolicyError) else "transport"
                )
                self.run._mark_failed(reason, event=event)

    def _pending_entry(self) -> bool:
        with self.run._connection(write=False) as connection:
            return bool(self._row(connection)["entry_pending"])

    def _abort_entry(self) -> None:
        with self.run._connection() as connection:
            row = self._row(connection)
            if not row["entry_pending"] or row["entered"]:
                self.run._deny("accounting")
            connection.execute("UPDATE leases SET entry_pending=0 WHERE id=?", (self.lease_id,))

    def _receipt_entry(self) -> None:
        # Receipt of a past entry must not reapply admission/heartbeat/deadline gates.
        with self.run._connection() as connection:
            row = self._row(connection)
            if not row["entry_pending"] or row["entered"]:
                self.run._deny("accounting")
            connection.execute(
                "UPDATE leases SET entered=1,entry_pending=0 WHERE id=?", (self.lease_id,)
            )
            connection.execute("UPDATE run SET entered=entered+1")

    def read(self, reader: Callable[[int], bytes], maximum: int) -> bytes:
        with self.run._connection() as connection:
            self.run._guard(connection)
            row = self._row(connection)
            self._read_capacity(row, maximum)
            connection.execute("UPDATE leases SET pending=? WHERE id=?", (maximum, self.lease_id))
        try:
            payload = reader(maximum)
        except OSError, ValueError:
            self.run._deny("transport")
        self._receipt(payload, maximum)
        self.run.check_wait(0)
        return payload

    def _read_capacity(self, row: sqlite3.Row, maximum: int) -> None:
        if type(maximum) is not int or maximum <= 0:
            self.run._deny("authorization")
        if not row["entered"] or row["pending"] or row["entry_pending"]:
            self.run._deny("accounting")
        if maximum > row["allowance"] - row["consumed"]:
            self.run._deny("response_limit")

    def _receipt(self, payload: bytes, maximum: int) -> None:
        if not isinstance(payload, bytes) or len(payload) > maximum:
            self.run._deny("accounting")
        # Admission closure cannot erase bytes already returned by the reader.
        with self.run._connection() as connection:
            row = self._row(connection)
            if row["pending"] != maximum:
                self.run._deny("accounting")
            connection.execute(
                "UPDATE leases SET consumed=consumed+?,pending=0 WHERE id=?",
                (len(payload), self.lease_id),
            )
            connection.execute("UPDATE run SET consumed=consumed+?", (len(payload),))

    def release(self) -> None:
        with self.run._connection() as connection:
            row = self._row(connection, allow_retired=True)
            if row["retired"]:
                return  # The connection still validates authority on every repeat.
            if row["pending"] or row["entry_pending"]:
                return  # Unknown read progress retains its whole lease and capacity.
            unused = row["allowance"] - row["consumed"]
            connection.execute(
                "UPDATE run SET active=active-1,reserved=reserved-? WHERE active>0", (unused,)
            )
            # Retain at most one retirement fact per admitted, finite-budget attempt.
            connection.execute("UPDATE leases SET retired=1 WHERE id=?", (self.lease_id,))
