"""Temporary #768 origin capture for CI diagnosis; remove before final delivery."""

import json
import sys
import threading

import pytest

from nci_sip_acceptance.request_budget import ControlledRun

TARGETS = {"test_request_release_boundaries.py", "test_request_transport_bodies.py"}


def _frame_record(frame):
    values = {
        name: value
        for name in ("now", "heartbeat", "enabled", "stage", "timeout", "began")
        if type(value := frame.f_locals.get(name)) in (int, float, str, bool)
    }
    return {"function": frame.f_code.co_name, "line": frame.f_lineno, **values}


def _run_frames(frame, run):
    records = []
    while frame is not None:
        if frame.f_code.co_filename.endswith("/request_budget.py"):
            owner = frame.f_locals.get("self")
            if owner is run or getattr(owner, "run", None) is run:
                records.append(_frame_record(frame))
        frame = frame.f_back
    return records


def _active_frames(run):
    return {
        str(identity): frames
        for identity, frame in sys._current_frames().items()
        if (frames := _run_frames(frame, run))
    }


@pytest.fixture(autouse=True)
def record_ledger_refusal_origin(monkeypatch, request):
    if request.node.path.name not in TARGETS:
        return
    events = []
    request.node.ledger_probe_events = events
    original = ControlledRun._mark_failed

    def mark(run, reason, **kwargs):
        try:
            cause = kwargs.get("cause")
            record = {
                "run": run.descriptor.run_id,
                "reason": reason,
                "thread": threading.current_thread().name,
                "causeType": type(cause).__name__,
                "sqliteCode": getattr(cause, "sqlite_errorcode", None),
                "activeFrames": _active_frames(run),
            }
        except Exception as error:  # noqa: BLE001 - record diagnostic loss, never replace refusal.
            record = {"probeFailure": type(error).__name__}
        events.append(record)
        return original(run, reason, **kwargs)

    monkeypatch.setattr(ControlledRun, "_mark_failed", mark)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.failed and item.path.name in TARGETS:
        report.sections.append(
            (
                f"Captured stderr {report.when}",
                "Ledger refusal origins: " + json.dumps(getattr(item, "ledger_probe_events", [])),
            )
        )
