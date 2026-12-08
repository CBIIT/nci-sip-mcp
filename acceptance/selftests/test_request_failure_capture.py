"""Persisted refusal diagnostics identify their origin without changing admission."""

import ast
import inspect
import json
import os
import sqlite3
import sys
import textwrap
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
from outward_error import capture_outward_error
from test_request_supervision import authorization

from nci_sip_acceptance import request_budget
from nci_sip_acceptance.request_budget import ControlledRun
from nci_sip_acceptance.request_summary import project, publish
from nci_sip_mcp.errors import RequestPolicyError


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(request_budget, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    run = ControlledRun.create(authorization(), tmp_path)
    try:
        yield run, clock
    finally:
        run.close()


def test_stale_refusal_persists_its_origin_and_keeps_admission_closed(ledger):
    run, clock = ledger
    run.enable_supervision()
    publish(
        run.directory / "summary.json",
        project(run.snapshot(), run.authorization.limits, "incomplete"),
    )
    run.open()
    clock[0] = 1003.0
    with pytest.raises(RequestPolicyError) as refused:
        run.check_wait(0)
    assert refused.value.reason == "accounting"
    detail = run.failure_detail()
    assert detail is not None
    assert detail["category"] == "other"
    origin = detail["origin"]
    assert (origin["module"], origin["function"], origin["participant"]) == (
        "request_budget",
        "_fresh",
        "controller",
    )
    assert (origin["now"], origin["heartbeat"], origin["enabled"]) == (1003.0, 1000.0, 1)
    assert (origin["process_id"], origin["thread_id"]) == (os.getpid(), threading.get_ident())
    assert type(origin["line"]) is int and origin["line"] > 0
    assert json.loads((run.directory / "failed.detail").read_text()) == detail
    clock[0] = 1000.0
    with pytest.raises(RequestPolicyError) as closed:
        run.check_wait(0)
    assert closed.value.reason == "closed"
    assert run.failure_detail() == detail
    assert run.snapshot().failure == "accounting"


def test_busy_refusal_names_the_observed_transaction_holder(ledger, monkeypatch):
    run, _clock = ledger
    run.open()
    held, release = threading.Event(), threading.Event()
    errors = []
    original = run._guard

    def pause_holder(connection, delay=0):
        if threading.current_thread().name == "ledger-holder":
            held.set()
            assert release.wait(10), "The test did not release its known holder"
        return original(connection, delay)

    def hold():
        with capture_outward_error(errors):
            run.authorize_participant("holder-work")

    monkeypatch.setattr(run, "_guard", pause_holder)
    worker = threading.Thread(target=hold, name="ledger-holder")
    worker.start()
    try:
        assert held.wait(10), "The known holder did not enter its transaction"
        monkeypatch.setattr(request_budget, "BUSY_SECONDS", 0.0)
        with pytest.raises(RequestPolicyError) as refused:
            run.authorize_participant("contender")
        assert refused.value.reason == "accounting"
        detail = run.failure_detail()
        assert detail is not None
        assert (detail["category"], detail["sqlite_errorcode"], detail["sqlite_errorname"]) == (
            "sqlite",
            5,
            "SQLITE_BUSY",
        )
        assert (detail["lock_holder_scope"], detail["lock_holder_status"]) == (
            "process",
            "observed",
        )
        (holder,) = detail["lock_holders"]
        assert (holder["process_id"], holder["thread_id"], holder["participant"]) == (
            os.getpid(),
            worker.ident,
            "controller",
        )
        assert (holder["module"], holder["function"]) == (
            "request_budget",
            "authorize_participant",
        )
    finally:
        release.set()
        worker.join(10)
    assert not worker.is_alive()
    assert len(errors) == 1 and type(errors[0]) is RequestPolicyError
    assert errors[0].reason == "closed"
    assert run.snapshot().failure == "accounting"


def test_unobserved_holder_is_not_invented(ledger, monkeypatch):
    run, _clock = ledger
    run.open()
    monkeypatch.setattr(request_budget, "BUSY_SECONDS", 0.0)
    with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as blocker, blocker:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(RequestPolicyError) as refused:
            run.authorize_participant("contender")
    assert refused.value.reason == "accounting"
    detail = run.failure_detail()
    assert detail is not None
    assert (detail["lock_holder_scope"], detail["lock_holder_status"], detail["lock_holders"]) == (
        "process",
        "unobserved",
        [],
    )
    assert run.snapshot().failure == "accounting"


def test_capture_failure_keeps_the_original_busy_refusal_and_marks_diagnostic_loss(
    ledger, monkeypatch
):
    run, _clock = ledger
    run.open()

    def unavailable():
        raise RuntimeError("private diagnostic failure")

    monkeypatch.setattr(sys, "_current_frames", unavailable)
    monkeypatch.setattr(request_budget, "BUSY_SECONDS", 0.0)
    with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as blocker, blocker:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(RequestPolicyError) as refused:
            run.authorize_participant("contender")
    assert refused.value.reason == "accounting"
    detail = run.failure_detail()
    assert detail == {
        "category": "sqlite",
        "sqlite_errorcode": 5,
        "sqlite_errorname": "SQLITE_BUSY",
        "capture_error": True,
    }
    assert "private" not in (run.directory / "failed.detail").read_text()
    assert run.snapshot().failure == "accounting"


def test_interrupted_registration_cannot_leave_a_former_holder(ledger, monkeypatch):
    run, _clock = ledger
    run.open()
    interrupt = KeyboardInterrupt("owned interruption")
    actual = request_budget.begin_observation
    errors = []

    def interrupted(*args, **kwargs):
        actual(*args, **kwargs)
        raise interrupt

    def actor():
        with capture_outward_error(errors):
            run.authorize_participant("never-entered")

    with monkeypatch.context() as patch:
        patch.setattr(request_budget, "begin_observation", interrupted)
        worker = threading.Thread(target=actor, name="interrupted-holder")
        worker.start()
        worker.join(10)
        assert not worker.is_alive()
    assert errors == [interrupt]
    assert run.snapshot().failure is None
    monkeypatch.setattr(request_budget, "BUSY_SECONDS", 0.0)
    with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as blocker, blocker:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(RequestPolicyError) as refused:
            run.authorize_participant("contender")
    assert refused.value.reason == "accounting"
    detail = run.failure_detail()
    assert detail is not None
    assert (detail["lock_holder_status"], detail["lock_holders"]) == ("unobserved", [])


@pytest.mark.parametrize(
    "change,accepted", [({}, True), ({"line": True}, False), ({"secret": "private"}, False)]
)
def test_detail_reader_accepts_only_the_closed_origin_record(ledger, change, accepted):
    run, _clock = ledger
    origin = {
        "module": "request_budget",
        "function": "_fresh",
        "line": 1,
        "process_id": 1,
        "thread_id": 2,
        "participant": "controller",
        "now": 1003.0,
        "heartbeat": 1000.0,
        "enabled": 1,
    }
    origin.update(change)
    detail = {"category": "other", "origin": origin}
    (run.directory / "failed.detail").write_text(json.dumps(detail))
    assert run.failure_detail() == (detail if accepted else None)


@pytest.fixture
def observed_origin():
    return {
        "module": "request_budget",
        "function": "_fresh",
        "line": 1,
        "process_id": 1,
        "thread_id": 2,
        "participant": "controller",
        "now": 1003.0,
        "heartbeat": 1000.0,
        "enabled": 1,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("module", []),
        ("function", 1),
        ("participant", None),
        ("participant", "private/path"),
        ("line", True),
        ("process_id", True),
        ("process_id", 0),
        ("thread_id", True),
        ("thread_id", "private"),
        ("now", float("inf")),
        ("heartbeat", "private"),
        ("enabled", True),
    ],
)
def test_malformed_origin_is_not_read_as_authority(ledger, observed_origin, field, value):
    run, _clock = ledger
    observed_origin[field] = value
    (run.directory / "failed.detail").write_text(
        json.dumps({"category": "other", "origin": observed_origin})
    )
    assert run.failure_detail() is None
    run.open()
    run.check_wait(0)
    assert run.snapshot().state == "open"


@pytest.mark.parametrize(
    "change",
    [
        {"lock_holder_scope": "system"},
        {"lock_holders": "private"},
        {"lock_holders": [{}]},
        {"lock_holder_status": "unobserved"},
        {"sqlite_errorcode": 10, "sqlite_errorname": "SQLITE_IOERR"},
        {"capture_error": False},
        {"origin": {}},
    ],
)
def test_malformed_holder_capture_is_not_read_as_authority(ledger, observed_origin, change):
    run, _clock = ledger
    detail = {
        "category": "sqlite",
        "sqlite_errorcode": 5,
        "sqlite_errorname": "SQLITE_BUSY",
        "lock_holders": [observed_origin],
        "lock_holder_scope": "process",
        "lock_holder_status": "observed",
    }
    detail.update(change)
    (run.directory / "failed.detail").write_text(json.dumps(detail))
    assert run.failure_detail() is None
    run.open()
    run.check_wait(0)
    assert run.snapshot().state == "open"


def explicit_refusal_line(method, *, last=False):
    """The selected storage guard's body owns the reported site, not a fixed line literal."""
    source, first = inspect.getsourcelines(method)
    function = ast.parse(textwrap.dedent("".join(source))).body[0]
    guards = [node for node in function.body if isinstance(node, ast.If)]
    guard = guards[-1] if last else guards[0]
    return first + guard.body[0].lineno - 1


def test_null_counter_reports_the_explicit_storage_refusal(ledger):
    run, _clock = ledger
    run.open()
    with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection, connection:
        connection.execute("UPDATE run SET logical=NULL")
    with pytest.raises(RequestPolicyError) as refused:
        run.snapshot()
    assert type(refused.value) is RequestPolicyError and refused.value.reason == "accounting"
    detail = run.failure_detail()
    assert detail is not None
    assert detail["origin"]["function"] == "_count"
    assert detail["origin"]["line"] == explicit_refusal_line(run._count)


def test_missing_lease_reports_the_explicit_storage_refusal(ledger):
    run, _clock = ledger
    run.open()
    with (
        pytest.raises(RequestPolicyError) as refused,
        run.logical(run.authorization.grants[0]) as logical,
        logical.attempt(response_limit=8) as lease,
    ):
        with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection, connection:
            connection.execute("DELETE FROM leases")
        lease.release()
    assert type(refused.value) is RequestPolicyError and refused.value.reason == "accounting"
    detail = run.failure_detail()
    assert detail is not None
    assert detail["origin"]["function"] == "_row"
    assert detail["origin"]["line"] == explicit_refusal_line(lease._row)


def test_null_heartbeat_reports_the_explicit_storage_refusal(ledger):
    run, _clock = ledger
    run.enable_supervision()
    publish(
        run.directory / "summary.json",
        project(run.snapshot(), run.authorization.limits, "incomplete"),
    )
    run.open()
    with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection, connection:
        connection.execute("UPDATE supervision SET heartbeat=NULL")
    try:
        with pytest.raises(RequestPolicyError) as refused:
            run.check_wait(0)
        assert type(refused.value) is RequestPolicyError and refused.value.reason == "accounting"
        detail = run.failure_detail()
        assert detail is not None
        assert detail["origin"]["function"] == "_heartbeat_value"
        assert detail["origin"]["line"] == explicit_refusal_line(run._heartbeat_value, last=True)
    finally:
        with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection, connection:
            connection.execute("UPDATE supervision SET heartbeat=1000.0")
