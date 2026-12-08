"""Sanitized, best-effort observations beside the authoritative refusal marker."""

from __future__ import annotations

import math
import os
import re
import sqlite3
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from types import FrameType
from typing import Literal, NotRequired, TypedDict

# Only these SQLite codes may leave the process; messages and exception class names may not.
SQLITE_NAMES = {
    5: "SQLITE_BUSY",
    261: "SQLITE_BUSY_RECOVERY",
    517: "SQLITE_BUSY_SNAPSHOT",
    773: "SQLITE_BUSY_TIMEOUT",
    6: "SQLITE_LOCKED",
    262: "SQLITE_LOCKED_SHAREDCACHE",
    518: "SQLITE_LOCKED_VTAB",
    10: "SQLITE_IOERR",
    14: "SQLITE_CANTOPEN",
    11: "SQLITE_CORRUPT",
    26: "SQLITE_NOTADB",
    8: "SQLITE_READONLY",
    13: "SQLITE_FULL",
    7: "SQLITE_NOMEM",
}
_CONTENTION = frozenset(
    code for code, name in SQLITE_NAMES.items() if name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED"))
)
type OriginModule = Literal["request_budget", "request_supervision"]
_MODULE_NAMES: dict[str, OriginModule] = {
    "request_budget": "request_budget",
    "request_supervision": "request_supervision",
}
_MODULE_FILES = {str(Path(__file__).with_name(name + ".py")): name for name in _MODULE_NAMES}
type ObservationToken = tuple[Path, object]
_TRANSACTIONS: dict[ObservationToken, FrameObservation] = {}


class FrameIdentity(TypedDict):
    line: int
    process_id: int
    thread_id: int


class FrameObservation(FrameIdentity):
    module: OriginModule
    function: str
    participant: str
    now: NotRequired[float]
    heartbeat: NotRequired[float]
    enabled: NotRequired[int]


class FailureDetail(TypedDict):
    category: Literal["sqlite", "other"]
    sqlite_errorcode: NotRequired[int]
    sqlite_errorname: NotRequired[str]
    origin: NotRequired[FrameObservation]
    lock_holders: NotRequired[list[FrameObservation]]
    lock_holder_scope: NotRequired[Literal["process"]]
    lock_holder_status: NotRequired[Literal["observed", "unobserved"]]
    capture_error: NotRequired[Literal[True]]


def failure_detail(cause: BaseException | None) -> FailureDetail:
    detail: FailureDetail = {"category": "other"}
    if isinstance(cause, sqlite3.Error):
        detail["category"] = "sqlite"
        code = getattr(cause, "sqlite_errorcode", None)
        name = getattr(cause, "sqlite_errorname", None)
        if type(code) is int and code in SQLITE_NAMES and SQLITE_NAMES[code] == name:
            detail["sqlite_errorcode"], detail["sqlite_errorname"] = code, SQLITE_NAMES[code]
    return detail


def _extra_fields(source: Mapping[str, object], record: FrameObservation) -> None:
    now, heartbeat, enabled = source.get("now"), source.get("heartbeat"), source.get("enabled")
    if type(now) is float and math.isfinite(now):
        record["now"] = now
    if type(heartbeat) is float and math.isfinite(heartbeat):
        record["heartbeat"] = heartbeat
    if type(enabled) is int:
        record["enabled"] = enabled


def _observation(
    frame: FrameType, directory: Path, thread_id: int, *, line: int | None = None
) -> FrameObservation | None:
    name = _MODULE_FILES.get(frame.f_code.co_filename)
    if name is None:
        return None
    owner = frame.f_locals.get("self")
    run = getattr(owner, "run", owner)
    participant = getattr(run, "participant", None)
    if getattr(run, "directory", None) != directory:
        return None
    if (
        not isinstance(participant, str)
        or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", participant) is None
    ):
        return None
    record: FrameObservation = {
        "module": _MODULE_NAMES[name],
        "function": frame.f_code.co_name,
        "line": frame.f_lineno if line is None else line,
        "process_id": os.getpid(),
        "thread_id": thread_id,
        "participant": participant,
    }
    _extra_fields(frame.f_locals, record)
    return record


def _exception_origin(cause: BaseException | None, directory: Path) -> FrameObservation | None:
    trace = cause.__traceback__ if cause is not None else None
    origin = None
    while trace is not None:
        observed = _observation(
            trace.tb_frame, directory, threading.get_ident(), line=trace.tb_lineno
        )
        if observed is not None:
            origin = observed
        trace = trace.tb_next
    return origin


def _stack_origin(directory: Path) -> FrameObservation | None:
    frame = sys._getframe(1)
    fallback = None
    try:
        while frame is not None:
            observed = _observation(frame, directory, threading.get_ident())
            if observed is not None:
                fallback = observed
                if observed["function"] not in (
                    "_mark_failed",
                    "_deny",
                    "_refuse_connection",
                    "_connection",
                ):
                    return observed
            frame = frame.f_back
        return fallback
    finally:
        del frame


def begin_observation(token: ObservationToken) -> None:
    """Observe an acquired transaction; failure to observe grants no authority."""
    try:
        observed = _stack_origin(token[0])
        if observed is not None:
            _TRANSACTIONS[token] = observed
    except Exception:  # noqa: BLE001 - unavailable observation remains explicitly unobserved.
        return


def end_observation(token: ObservationToken) -> None:
    _TRANSACTIONS.pop(token, None)


def _holder(frame: FrameType | None, directory: Path, thread_id: int) -> FrameObservation | None:
    while frame is not None:
        observed = _observation(frame, directory, thread_id)
        if observed is not None:
            return observed
        frame = frame.f_back
    return None


def _holders(directory: Path) -> list[FrameObservation]:
    current = threading.get_ident()
    frames = sys._current_frames()
    return [
        _holder(frames.get(observed["thread_id"]), directory, observed["thread_id"]) or observed
        for (path, _token), observed in _TRANSACTIONS.copy().items()
        if path == directory and observed["thread_id"] != current
    ]


def _accounting_capture(
    detail: FailureDetail, cause: BaseException | None, directory: Path
) -> None:
    if detail["category"] == "other":
        origin = _exception_origin(cause, directory) or _stack_origin(directory)
        if origin is not None:
            detail["origin"] = origin
    elif detail.get("sqlite_errorcode") in _CONTENTION:
        holders = _holders(directory)
        detail["lock_holders"] = holders
        detail["lock_holder_scope"] = "process"
        detail["lock_holder_status"] = "observed" if holders else "unobserved"


def capture_detail(reason: str, cause: BaseException | None, directory: Path) -> FailureDetail:
    detail: FailureDetail = {"category": "other"}
    try:
        detail = failure_detail(cause)
        if reason == "accounting":
            _accounting_capture(detail, cause, directory)
    except Exception:  # noqa: BLE001 - mark diagnostic loss without replacing the refusal.
        detail["capture_error"] = True
    return detail


def _frame_identity(value: Mapping[object, object]) -> FrameIdentity | None:
    line, process, thread = value.get("line"), value.get("process_id"), value.get("thread_id")
    if type(line) is not int or type(process) is not int or type(thread) is not int:
        return None
    if min(line, process, thread) < 1:
        return None
    return {"line": line, "process_id": process, "thread_id": thread}


def _frame_base(value: Mapping[object, object]) -> FrameObservation | None:
    raw_module, function, participant = (
        value.get("module"),
        value.get("function"),
        value.get("participant"),
    )
    module = _MODULE_NAMES.get(raw_module) if isinstance(raw_module, str) else None
    if module is None or not isinstance(function, str):
        return None
    if (
        not isinstance(participant, str)
        or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", participant) is None
    ):
        return None
    identity = _frame_identity(value)
    if identity is None:
        return None
    return {**identity, "module": module, "function": function, "participant": participant}


def _validated_frame(value: object) -> FrameObservation | None:
    if not isinstance(value, dict):
        return None
    frame = _frame_base(value)
    if frame is None:
        return None
    _extra_fields(value, frame)
    return frame if frame == value else None


def _validated_frames(value: object) -> list[FrameObservation] | None:
    if not isinstance(value, list):
        return None
    frames = []
    for row in value:
        frame = _validated_frame(row)
        if frame is None:
            return None
        frames.append(frame)
    return frames


def _base_detail(value: Mapping[object, object]) -> FailureDetail | None:
    if value.get("category") == "other":
        return {"category": "other"}
    if value.get("category") != "sqlite":
        return None
    candidate: FailureDetail = {"category": "sqlite"}
    code = value.get("sqlite_errorcode")
    if type(code) is int and code in SQLITE_NAMES:
        candidate["sqlite_errorcode"], candidate["sqlite_errorname"] = code, SQLITE_NAMES[code]
    return candidate


def _copy_origin(value: Mapping[object, object], candidate: FailureDetail) -> bool:
    if "origin" not in value:
        return True
    origin = _validated_frame(value["origin"])
    if origin is None or candidate["category"] != "other":
        return False
    candidate["origin"] = origin
    return True


def _copy_holders(value: Mapping[object, object], candidate: FailureDetail) -> bool:
    if "lock_holders" not in value:
        return True
    holders = _validated_frames(value["lock_holders"])
    if holders is None or candidate.get("sqlite_errorcode") not in _CONTENTION:
        return False
    candidate["lock_holders"] = holders
    candidate["lock_holder_scope"] = "process"
    candidate["lock_holder_status"] = "observed" if holders else "unobserved"
    return True


def validated_detail(value: object) -> FailureDetail | None:
    if not isinstance(value, dict):
        return None
    candidate = _base_detail(value)
    if candidate is None:
        return None
    if not _copy_origin(value, candidate) or not _copy_holders(value, candidate):
        return None
    if value.get("capture_error") is True:
        candidate["capture_error"] = True
    return candidate if value == candidate else None
