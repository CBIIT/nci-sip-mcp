"""Explicit diagnostic callers own a truthful summary and a finite child lifecycle."""

import ast
import hashlib
import importlib
import importlib.util
import inspect
import json
import os
import select
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from child_pipe import read_child_lines
from outward_error import capture_outward_error

import nci_sip_mcp
from nci_sip_acceptance import (
    __file__ as acceptance_file,
)
from nci_sip_acceptance import (
    request_budget,
    request_supervision,
)
from nci_sip_acceptance.request_authorization import Authorization, Limits, RequestGrant
from nci_sip_mcp.http_client import RequestPolicyError, _Attempt, _TransportStart

KNOWN_BODY_BYTES = 5
OBSERVED_FAILURE_COUNT = 2
# Logical age beyond the production six-second stale window, not a wall-clock wait.
EXPIRED_HEARTBEAT_AGE = 7.0
CONTROLLER_MILESTONE_SECONDS = 5


def failure_leaves(error):
    if isinstance(error, BaseExceptionGroup):
        return [leaf for child in error.exceptions for leaf in failure_leaves(child)]
    return [error]


def marker_publication_failure(monkeypatch, run, active, stage="open", error=None):
    original_open = Path.open
    failures = []

    def open_marker(path, mode="r", *args, **options):
        if active.is_set() and path == run.directory / "failed" and mode == "x":
            if stage == "open":
                failures.append("marker")
                raise PermissionError("private marker publication diagnostic")
            stream = original_open(path, mode, *args, **options)

            @contextmanager
            def after_close():
                with stream:
                    yield stream
                failures.append("marker")
                if error is not None:
                    raise error
                raise OSError("synthetic post-close marker publication failure")

            return after_close()
        return original_open(path, mode, *args, **options)

    monkeypatch.setattr(Path, "open", open_marker)
    return failures


def latch_prior_failure(owner, origin):
    run = owner.run
    if origin == "attached":
        run.authorize_participant("prior")
        run = request_budget.ControlledRun.attach(
            run.descriptor, authorization(), participant="prior"
        )
    reason = "transport" if origin == "transport" else "accounting"
    with pytest.raises(RequestPolicyError) as caught:
        run._deny(reason)
    return reason, caught.value if run is owner.run else None


def authorization():
    return Authorization((RequestGrant("GET", "http://127.0.0.1:9/probe", ()),), Limits(), "a" * 64)


def supervisor(directory):
    # Drive the new public entry point without turning its absence into collection failure.
    name = "nci_sip_acceptance.request_supervision"
    assert importlib.util.find_spec(name) is not None, "An owned caller needs SupervisedRun"
    return importlib.import_module(name).SupervisedRun.create(authorization(), directory)


def test_initial_summary_precedes_admission(tmp_path):
    """Given a fresh run, entering publishes strict incomplete state before opening it."""
    owner = supervisor(tmp_path)
    with owner:
        run = owner.run
        summary = json.loads((run.directory / "summary.json").read_text())
        assert summary == {
            "schemaVersion": 2,
            "runId": run.descriptor.run_id,
            "policySha256": "a" * 64,
            "state": "incomplete",
            "limits": {
                "logical": 256,
                "attempts": 768,
                "per_logical": 3,
                "concurrent": 4,
                "seconds": 1800.0,
                "response_bytes": 1048576,
                "total_bytes": 67108864,
            },
            "reservations": {"logical": 0, "attempts": 0, "bodyBytes": 0},
            "observed": {"transportEntries": 0, "bodyBytes": 0, "peakActive": 0},
            "observationComplete": True,
        }
        assert run.snapshot().state == "open"
        assert owner.snapshot() == summary
    completed = json.loads((run.directory / "summary.json").read_text())
    assert completed == summary | {"state": "completed"}
    assert run.snapshot().state == "closed"


def test_failed_initial_publication_never_admits_work(tmp_path, monkeypatch):
    """A caller trying admission at the publication boundary must still be refused."""
    owner = supervisor(tmp_path)
    admitted = []

    def fail_replace(_source, _destination):
        try:
            with owner.run.logical(authorization().grants[0]):
                admitted.append(True)
        except RequestPolicyError:
            admitted.append(False)
        raise OSError("private publication path")

    monkeypatch.setattr("os.replace", fail_replace)
    with pytest.raises(RequestPolicyError), owner:
        pytest.fail("A failed initial publication cannot enter the caller body")
    assert admitted == [False]
    assert owner.run.snapshot().logical == 0
    assert not (owner.run.directory / "summary.json").exists()


def test_terminal_refusal_cannot_publish_completed(tmp_path):
    owner = supervisor(tmp_path)
    with pytest.raises(RequestPolicyError), owner, pytest.raises(RequestPolicyError):
        owner.run.check_wait(1801)
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert summary["state"] == "failed"
    assert summary["observationComplete"] is True


def test_caught_refusal_preserves_failed_state_and_five_known_bytes(tmp_path):
    entry = importlib.import_module("nci_sip_acceptance.request_supervision")
    original = authorization()
    auth = Authorization(original.grants, Limits(logical=1), original.policy_sha256)
    owner = entry.SupervisedRun.create(auth, tmp_path)
    with pytest.raises(RequestPolicyError), owner:
        with (
            owner.run.logical(auth.grants[0]) as logical,
            logical.attempt(response_limit=8) as lease,
        ):
            lease.transport(_TransportStart(lambda: None, _Attempt(1)), lambda: None)
            assert lease.read(lambda _maximum: b"hello", 5) == b"hello"
        with pytest.raises(RequestPolicyError), owner.run.logical(auth.grants[0]):
            pytest.fail("The second logical request exceeds its ceiling")
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert summary["state"] == "failed"
    assert summary["observationComplete"] is True
    assert summary["observed"]["bodyBytes"] == KNOWN_BODY_BYTES
    assert summary["reservations"]["bodyBytes"] == KNOWN_BODY_BYTES


def test_supervised_owner_cannot_open_before_initial_summary(tmp_path):
    owner = supervisor(tmp_path)
    with pytest.raises(RequestPolicyError):
        owner.run.open()
    assert owner.run.snapshot().state != "open"


def test_observer_start_failure_is_sanitized_and_closes_admission(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)

    def start_failure():
        raise OSError("private thread startup diagnostic")

    monkeypatch.setattr(owner._observer, "start", start_failure)
    failure = None
    try:
        with owner:
            pytest.fail("Observer startup failed")
    except (OSError, RequestPolicyError, BaseExceptionGroup) as error:
        failure = error
    assert type(failure) is RequestPolicyError
    assert str(failure) == "Controlled upstream request refused."
    assert owner.run.snapshot().state != "open"
    assert json.loads((owner.run.directory / "summary.json").read_text())["state"] == "failed"


def test_unresolved_receipt_prevents_normal_context_return(tmp_path):
    owner = supervisor(tmp_path)

    def lost_read(_maximum):
        raise OSError("unknown read progress")

    failure = None
    try:
        with (
            owner,
            owner.run.logical(authorization().grants[0]) as logical,
            logical.attempt(response_limit=8) as lease,
            pytest.raises(RequestPolicyError),
        ):
            lease.transport(_TransportStart(lambda: None, _Attempt(1)), lambda: None)
            lease.read(lost_read, 1)
    except (RequestPolicyError, BaseExceptionGroup) as error:
        failure = error
    assert type(failure) is RequestPolicyError
    snapshot = owner.run.snapshot()
    assert snapshot.active == 1 and snapshot.pending_receipts == 1
    assert snapshot.reserved_body_bytes == len(b"123456789")
    assert snapshot.consumed_body_bytes == 0
    assert json.loads((owner.run.directory / "summary.json").read_text())["state"] == "failed"


@pytest.mark.parametrize("operation", ["enable", "open", "heartbeat"])
def test_supervision_cannot_restart(tmp_path, operation):
    owner = supervisor(tmp_path)
    with owner:
        owner.run.authorize_participant("known")
    operations = {
        "enable": owner.run.enable_supervision,
        "open": owner.run.open,
        "heartbeat": owner.run.heartbeat,
    }
    with pytest.raises(RequestPolicyError):
        operations[operation]()
    assert owner.run.snapshot().state != "open"


@pytest.mark.parametrize(
    "fault",
    ["missing", "disabled", "duplicate", "invalid", "null", "range", "unmanaged", "infinite"],
)
def test_malformed_supervision_never_becomes_unmanaged(tmp_path, fault):
    owner = supervisor(tmp_path)
    with owner:
        pass
    queries = {
        "missing": "DELETE FROM supervision",
        "disabled": "UPDATE supervision SET enabled=0,heartbeat=NULL",
        "duplicate": "INSERT INTO supervision SELECT * FROM supervision",
        "invalid": "UPDATE supervision SET heartbeat=NULL",
        "null": "UPDATE supervision SET enabled=NULL",
        "range": "UPDATE supervision SET enabled=2",
        "unmanaged": "UPDATE supervision SET enabled=0",
        "infinite": "UPDATE supervision SET heartbeat=9e999",
    }
    with sqlite3.connect(owner.run.directory / "ledger.sqlite") as connection:
        connection.execute(queries[fault])
    connection.close()
    with pytest.raises(RequestPolicyError):
        owner.snapshot()


def test_stale_refusal_preserves_post_read_receipt(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    with pytest.raises(RequestPolicyError), owner:
        now = request_budget._clock()
        with monkeypatch.context() as clock:

            def reader(_maximum):
                clock.setattr(request_budget, "_clock", lambda: now + 7)
                return b"hello"

            with (
                owner.run.logical(authorization().grants[0]) as logical,
                logical.attempt(response_limit=8) as lease,
                pytest.raises(RequestPolicyError),
            ):
                lease.transport(_TransportStart(lambda: None, _Attempt(1)), lambda: None)
                lease.read(reader, KNOWN_BODY_BYTES)
    summary = owner.snapshot()
    assert summary["state"] == "failed"
    assert summary["observed"]["bodyBytes"] == KNOWN_BODY_BYTES
    assert summary["reservations"]["bodyBytes"] == KNOWN_BODY_BYTES
    assert summary["observationComplete"] is True


def test_live_observer_after_join_timeout_prevents_completed_success(tmp_path):
    owner = supervisor(tmp_path)
    release = threading.Event()
    # Keep the observer held through normal expiry, but let an unbounded join return.
    owner._observer = threading.Thread(
        target=release.wait, args=(4 * request_supervision.JOIN_SECONDS,)
    )
    try:
        with (
            pytest.raises(RequestPolicyError),
            owner,
            owner.run.logical(authorization().grants[0]) as logical,
            logical.attempt(response_limit=8) as lease,
        ):
            lease.transport(_TransportStart(lambda: None, _Attempt(1)), lambda: None)
            assert lease.read(lambda _maximum: b"hello", KNOWN_BODY_BYTES) == b"hello"
        assert owner._observer.is_alive(), "Shutdown must report the still-held observer"
        summary = json.loads((owner.run.directory / "summary.json").read_text())
        assert summary["state"] == "failed"
        assert summary["observationComplete"] is True
        assert summary["observed"]["bodyBytes"] == KNOWN_BODY_BYTES
        assert owner.run.snapshot().pending_receipts == 0
    finally:
        release.set()
        if owner._observer.ident is not None:
            owner._observer.join(timeout=CONTROLLER_MILESTONE_SECONDS)
        assert not owner._observer.is_alive()


def test_initiating_and_cleanup_failures_remain_in_order(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    initiating = KeyError("initiating caller failure")
    original_join = owner._join

    def failed_join():
        original_join()
        raise RequestPolicyError("accounting")

    monkeypatch.setattr(owner, "_join", failed_join)
    with pytest.raises(BaseExceptionGroup) as caught, owner:
        raise initiating
    assert caught.value.exceptions[0] is initiating
    assert type(caught.value.exceptions[1]) is RequestPolicyError
    assert not owner._observer.is_alive()
    assert json.loads((owner.run.directory / "summary.json").read_text())["state"] == "failed"


def test_admission_closes_before_observer_stop_signal(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    original_set = owner._stop.set
    admitted = []

    def observe_stop_signal():
        try:
            with owner.run.logical(authorization().grants[0]):
                admitted.append(True)
        except RequestPolicyError:
            admitted.append(False)
        original_set()

    monkeypatch.setattr(owner._stop, "set", observe_stop_signal)
    try:
        with owner:
            pass
    except RequestPolicyError:
        pass  # The deliberately probed closed admission is itself terminal (F102-7).
    assert admitted == [False]
    assert owner.run.snapshot().logical == 0


@pytest.mark.parametrize("observed", [False, True])
def test_caught_refusal_has_one_stable_outer_reason(tmp_path, observed):
    owner = supervisor(tmp_path)
    with pytest.raises(RequestPolicyError) as outer, owner:
        with pytest.raises(RequestPolicyError):
            owner.run.check_wait(1801)
        if observed:
            assert owner._stop.wait(3), "The real observer did not observe terminal refusal"
    assert outer.value.reason == "deadline"
    assert owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize("prior", [None, "transport", "accounting", "attached"])
@pytest.mark.parametrize("marker_stage", [None, "open", "after_close"])
def test_one_close_failure_is_one_event_with_prior_failure_preserved(
    tmp_path, monkeypatch, prior, marker_stage
):
    owner = supervisor(tmp_path)
    failed = []
    active = threading.Event()
    marker_errors = marker_publication_failure(monkeypatch, owner.run, active, marker_stage)

    def fail_close():
        failed.append("close")
        if marker_stage is not None:
            active.set()
        raise OSError("private close diagnostic")

    monkeypatch.setattr(owner.run, "close", fail_close)
    failure = None
    prior_error = None
    prior_reason = None
    try:
        with owner:
            if prior:
                prior_reason, prior_error = latch_prior_failure(owner, prior)
    except (RequestPolicyError, BaseExceptionGroup) as error:
        failure = error
    record_failed = {None: 0, "open": 1, "after_close": int(prior is None)}[marker_stage]
    expected = ["accounting"] * (1 + record_failed)
    if prior:
        expected.insert(0, prior_reason)
    assert type(failure) is (ExceptionGroup if len(expected) > 1 else RequestPolicyError)
    errors = failure_leaves(failure)
    if prior_error is not None:
        assert errors[0] is prior_error
    assert [error.reason for error in errors] == expected
    assert failed == ["close"]
    assert marker_errors == ["marker"] * record_failed
    assert not owner._observer.is_alive()
    assert owner.run.snapshot().state == "failed"
    assert owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize("prior", [False, True])
def test_real_close_contention_preserves_original_failure_events(tmp_path, monkeypatch, prior):
    owner = supervisor(tmp_path)
    original_close = owner.run.close
    lock = sqlite3.connect(owner.run.directory / "ledger.sqlite")
    close_errors, prior_errors = [], []

    def close_and_release():
        try:
            original_close()
        except RequestPolicyError as error:
            close_errors.append(error)
            raise
        finally:
            lock.rollback()
            lock.close()

    monkeypatch.setattr(owner.run, "close", close_and_release)
    failure = None
    try:
        with owner:
            if prior:
                _reason, error = latch_prior_failure(owner, "accounting")
                prior_errors.append(error)
            lock.execute("BEGIN IMMEDIATE")
    except (RequestPolicyError, BaseExceptionGroup) as error:
        failure = error
    assert type(failure) is (ExceptionGroup if prior else RequestPolicyError)
    errors = failure.exceptions if prior else (failure,)
    assert list(errors) == prior_errors + close_errors
    assert len(close_errors) == 1 and close_errors[0].reason == "accounting"
    assert not owner._observer.is_alive()
    assert owner.run.snapshot().state == "failed" and owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize("reason,delay", [("deadline", 1801), ("accounting", 0)])
def test_later_marker_publication_keeps_earlier_local_latch(tmp_path, monkeypatch, reason, delay):
    owner = supervisor(tmp_path)
    active = threading.Event()
    active.set()
    marker_errors = marker_publication_failure(monkeypatch, owner.run, active)
    close_calls = []

    def fail_close():
        close_calls.append("close")
        raise OSError("synthetic later close failure")

    monkeypatch.setattr(owner.run, "close", fail_close)
    failure = None
    try:
        with owner:
            with closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as lock:
                if reason == "accounting":
                    assert owner.run.snapshot().state == "open"
                    lock.execute("BEGIN IMMEDIATE")
                try:
                    with pytest.raises(RequestPolicyError) as inner:
                        if reason == "accounting":
                            with owner.run.logical(owner.run.authorization.grants[0]):
                                pass
                        else:
                            owner.run.check_wait(delay)
                finally:
                    lock.rollback()
            assert inner.value.reason == "accounting"
            assert owner.run.snapshot().failure == reason
            active.clear()
    except (RequestPolicyError, BaseExceptionGroup) as error:
        failure = error
    assert type(failure) is ExceptionGroup
    assert [error.reason for error in failure_leaves(failure)] == [reason, "accounting"]
    assert (owner.run.directory / "failed").read_text() == reason
    assert marker_errors == ["marker"] and close_calls == ["close"]
    assert not owner._observer.is_alive() and owner.snapshot()["state"] == "failed"


def test_attached_constructor_cannot_change_controller_summary(tmp_path):
    owner = supervisor(tmp_path)
    entry = importlib.import_module("nci_sip_acceptance.request_supervision")
    with owner:
        owner.run.authorize_participant("attached")
        attached = request_budget.ControlledRun.attach(
            owner.run.descriptor, authorization(), participant="attached"
        )
        path = owner.run.directory / "summary.json"
        original = path.read_bytes()
        with pytest.raises(RequestPolicyError) as failure:
            entry.SupervisedRun(attached)
        assert failure.value.reason == "authorization"
        assert path.read_bytes() == original
    assert owner.snapshot()["state"] == "completed"


def test_unenrolled_constructor_rejection_preserves_unmanaged_caller(tmp_path):
    entry = importlib.import_module("nci_sip_acceptance.request_supervision")
    run = request_budget.ControlledRun.create(authorization(), tmp_path)
    failure = None
    try:
        entry.SupervisedRun(run)
    except (RequestPolicyError, BaseExceptionGroup) as error:
        failure = error
    assert type(failure) is RequestPolicyError
    assert not (run.directory / "summary.json").exists()
    run.open()
    assert run.snapshot().state == "open"
    run.close()


def test_closed_constructor_cannot_overwrite_completed_summary(tmp_path):
    owner = supervisor(tmp_path)
    entry = importlib.import_module("nci_sip_acceptance.request_supervision")
    with owner:
        pass
    path = owner.run.directory / "summary.json"
    original = path.read_bytes()
    with pytest.raises(RequestPolicyError) as failure:
        entry.SupervisedRun(owner.run)
    assert failure.value.reason == "authorization"
    assert path.read_bytes() == original


def finish_controller(controller: subprocess.Popen[bytes]) -> None:
    started = time.monotonic()
    cleanup_window = 5
    deadline = started + cleanup_window
    try:
        controller.communicate(b"x", timeout=4)
    except subprocess.TimeoutExpired:
        # Ask the child's faulthandler for both stacks before the original deadline.
        controller.send_signal(signal.SIGUSR1)
        try:
            controller.communicate(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as expired:
            # Popen.__exit__ would close both pipes and then wait without a deadline.
            controller.kill()
            controller.wait(timeout=5)
            trace = (expired.stderr or b"").decode(errors="replace")
            expired.add_note(
                f"{started:.6f} parent started communicate(b'x'); "
                f"{cleanup_window} s cleanup window expired\n{trace}"
            )
            raise
    sys.stderr.write(f"{time.monotonic():.6f} parent reaped controller: {controller.returncode}\n")


def test_controller_timeout_retains_shutdown_trace_and_reaps_child():
    script = """
import faulthandler, signal, sys, threading
faulthandler.register(signal.SIGUSR1)
print('ready', flush=True)
received = sys.stdin.buffer.read(1)
assert received == b'x'
print('shutdown entered after stdin read', file=sys.stderr, flush=True)
threading.Event().wait()
"""
    with subprocess.Popen(  # noqa: S603 - synthetic owned child, no external commands.
        [sys.executable, "-I", "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as controller:
        try:
            assert controller.stdout is not None
            ready, _, _ = select.select([controller.stdout], [], [], 5)
            assert ready and controller.stdout.readline() == b"ready\n"
            with pytest.raises(subprocess.TimeoutExpired) as failure:
                finish_controller(controller)
            assert controller.returncode == -signal.SIGKILL
            notes = "\n".join(getattr(failure.value, "__notes__", ()))
            assert "shutdown entered after stdin read" in notes
            assert 'File "<string>"' in notes and "in wait" in notes
        finally:
            if controller.poll() is None:
                controller.kill()
                controller.wait(timeout=5)


def controller_descriptor(controller: subprocess.Popen[bytes]) -> request_budget.RunDescriptor:
    assert controller.stdout is not None
    frame = bytearray()
    read_child_lines([(controller.stdout, frame)], time.monotonic() + CONTROLLER_MILESTONE_SECONDS)
    assert frame.endswith(b"\n"), "Owned controller did not announce its descriptor"
    return request_budget.RunDescriptor.from_record(json.loads(frame))


def pause_controller(controller: subprocess.Popen[bytes]) -> None:
    sys.stderr.write(f"{time.monotonic():.6f} parent SIGSTOP\n")
    controller.send_signal(signal.SIGSTOP)
    with ThreadPoolExecutor(max_workers=1) as waiter:
        # WNOWAIT leaves exit status with Popen. Killing on timeout wakes the waiter.
        stopped = waiter.submit(
            os.waitid, os.P_PID, controller.pid, os.WSTOPPED | os.WEXITED | os.WNOWAIT
        )
        try:
            status = stopped.result(timeout=CONTROLLER_MILESTONE_SECONDS)
        finally:
            if not stopped.done():
                controller.kill()
    assert status is not None and status.si_code == os.CLD_STOPPED


def advance_past_heartbeat(clock):
    expired = request_budget._clock() + EXPIRED_HEARTBEAT_AGE
    clock.setattr(request_budget, "_clock", lambda: expired)


@pytest.mark.parametrize("owner_state", ["paused", "lost"])
def test_actual_controller_loss_refuses_attached_participant(tmp_path, monkeypatch, owner_state):
    roots = [str(Path(filename).parents[1]) for filename in (acceptance_file, nci_sip_mcp.__file__)]
    script = """
import atexit,faulthandler,sys,json,signal,time
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
from nci_sip_acceptance.request_authorization import Authorization,Limits,RequestGrant
from nci_sip_acceptance.request_budget import ControlledRun
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.errors import RequestPolicyError

def stage(name):
    print(f'{time.monotonic():.6f} child {name}', file=sys.stderr, flush=True)

def trace(cls, name):
    original = getattr(cls, name, None)
    if original is None:
        stage(name + ':untraced')
        return

    def traced(self, *args, **kwargs):
        stage(name + ':begin')
        try:
            result = original(self, *args, **kwargs)
        except RequestPolicyError as refusal:
            stage(f'{name}:refused {refusal.reason}')
            raise
        stage(name + ':end')
        return result
    setattr(cls, name, traced)

faulthandler.register(signal.SIGUSR1)
atexit.register(stage, 'interpreter exit started')
for name in ('heartbeat', '_check_missed_pulse', 'close'):
    trace(ControlledRun, name)
for name in ('_cleanup', '_join', '_finalize', '_publish'):
    trace(SupervisedRun, name)

auth=Authorization((RequestGrant('GET','http://127.0.0.1:9/probe',()),),Limits(),'a'*64)
with SupervisedRun.create(auth,Path(sys.argv[3])) as owner:
    owner.run.authorize_participant('participant')
    stage('stdin:waiting')
    print(json.dumps(owner.run.descriptor.to_record()), flush=True)
    received = sys.stdin.buffer.read(1)
    stage(f'stdin:read {received!r}; shutdown:begin')
"""
    with subprocess.Popen(  # noqa: S603 - explicit owned controller with injected source roots.
        [sys.executable, "-I", "-c", script, *roots, str(tmp_path / "runs")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as controller:
        try:
            run = request_budget.ControlledRun.attach(
                controller_descriptor(controller), authorization(), participant="participant"
            )
            if owner_state == "paused":
                pause_controller(controller)
            else:
                controller.terminate()
                controller.wait(timeout=CONTROLLER_MILESTONE_SECONDS)
            with monkeypatch.context() as clock:
                advance_past_heartbeat(clock)
                with pytest.raises(RequestPolicyError) as caught:
                    run.check_wait(0)
            assert caught.value.reason == "accounting"
            assert run.snapshot().logical == 0
            sys.stderr.write(
                f"{time.monotonic():.6f} attached refusal: {caught.value.reason}; "
                f"immediate refusals: {run.immediate_refusals()}\n"
            )
        finally:
            if owner_state == "paused" and controller.poll() is None:
                sys.stderr.write(f"{time.monotonic():.6f} parent SIGCONT\n")
                controller.send_signal(signal.SIGCONT)
            try:
                finish_controller(controller)
            finally:
                if controller.poll() is None:
                    controller.kill()
                    controller.wait(timeout=CONTROLLER_MILESTONE_SECONDS)
        assert controller.returncode != 0
    expected = "failed" if owner_state == "paused" else "incomplete"
    assert json.loads((run.directory / "summary.json").read_text())["state"] == expected


@pytest.mark.parametrize("operation", ["heartbeat", "snapshot"])
def test_new_supervision_operations_recheck_private_identity(tmp_path, operation):
    owner = supervisor(tmp_path)
    actions = {
        "heartbeat": owner.run.heartbeat,
        "snapshot": owner.snapshot,
    }
    with pytest.raises(RequestPolicyError), owner:
        owner.run.authorize_participant("registered")
        actions[operation]()
        with closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as db, db:
            db.execute("UPDATE run SET policy=?", ("b" * 64,))
        try:
            with pytest.raises(RequestPolicyError) as caught:
                actions[operation]()
            assert caught.value.reason == "authorization"
        finally:
            with closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as db, db:
                db.execute("UPDATE run SET policy=?", ("a" * 64,))


def test_paused_real_observer_cannot_bypass_shutdown_budget(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    arrived, release = threading.Event(), threading.Event()
    observer = owner._observer
    original_pulse = owner._pulse
    original_join = observer.join
    shutdown_budget = 0.05
    join_timeouts = []

    def paused_pulse():
        original_pulse()
        arrived.set()
        release.wait()

    def expired_join(timeout=None):
        # Model expiry with the real observer still parked; final publication can take any time.
        join_timeouts.append(timeout)
        original_join(timeout=0)

    monkeypatch.setattr(owner, "_pulse", paused_pulse)
    monkeypatch.setattr(observer, "join", expired_join)
    monkeypatch.setattr(request_supervision, "JOIN_SECONDS", shutdown_budget)
    try:
        with pytest.raises(RequestPolicyError) as refused, owner:
            assert arrived.wait(10), "The real observer did not reach its pulse"
        assert join_timeouts == [shutdown_budget]
        assert type(refused.value) is RequestPolicyError and refused.value.reason == "accounting"
        assert observer.is_alive() and not release.is_set()
        assert owner.run.snapshot().state == "closed"
        summary = json.loads((owner.run.directory / "summary.json").read_text())
        assert summary["state"] == "failed" and summary["observationComplete"] is True
    finally:
        release.set()
        if observer.ident is not None:
            original_join(timeout=10)
        assert not observer.is_alive()


def test_interrupted_deadline_capture_still_joins_the_observer(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    interrupt = KeyboardInterrupt("deadline lock interrupted")
    lock = owner._deadline_lock
    release = threading.Event()
    observer = threading.Thread(target=release.wait)
    join_timeouts = []
    settled = []

    class InterruptedAcquisition(ExitStack):
        def __enter__(self):
            # Fail before entering the lock; settlement can still acquire it.
            monkeypatch.setattr(owner, "_deadline_lock", lock)
            raise interrupt

    def join(timeout=None):
        join_timeouts.append(timeout)
        release.set()
        observer_join(timeout)

    observer_join = observer.join
    monkeypatch.setattr(owner, "_observer", observer)
    monkeypatch.setattr(owner, "_deadline_lock", InterruptedAcquisition())
    monkeypatch.setattr(observer, "join", join)
    completion = SimpleNamespace(name="completion", finish=lambda _deadline: settled.append(True))
    try:
        with capture_outward_error() as captured, owner:
            owner.register_completion(completion, participant="interrupted-join")
        assert captured.error is interrupt
        assert join_timeouts == [request_supervision.JOIN_SECONDS]
        assert not observer.is_alive() and settled == [True]
        summary = json.loads((owner.run.directory / "summary.json").read_text())
        assert summary["state"] == "failed"
        assert owner.pending_owners == ()
    finally:
        release.set()
        if observer.ident is not None:
            observer_join(timeout=5)


def test_attached_participant_cannot_control_owner_observation(tmp_path):
    owner = supervisor(tmp_path)
    with pytest.raises(RequestPolicyError) as outer, owner:
        owner.run.authorize_participant("attached")
        attached = request_budget.ControlledRun.attach(
            owner.run.descriptor, authorization(), participant="attached"
        )
        with pytest.raises(RequestPolicyError):
            attached.heartbeat()
    assert outer.value.reason == "authorization"


@pytest.mark.parametrize("run", [None, object()])
def test_constructor_refuses_foreign_run_before_attribute_access(run):
    entry = importlib.import_module("nci_sip_acceptance.request_supervision")
    with pytest.raises(RequestPolicyError) as caught:
        entry.SupervisedRun(run)
    assert caught.value.reason == "authorization"


def test_reentry_is_closed_and_preserves_completed_summary(tmp_path):
    owner = supervisor(tmp_path)
    with owner:
        pass
    path = owner.run.directory / "summary.json"
    original = path.read_bytes()
    with pytest.raises(RequestPolicyError) as caught, owner:
        pytest.fail("A completed context cannot reenter")
    assert caught.value.reason == "closed" and path.read_bytes() == original


def test_unmanaged_heartbeat_refuses_implicit_supervision(tmp_path):
    run = request_budget.ControlledRun.create(authorization(), tmp_path)
    run.open()
    with pytest.raises(RequestPolicyError) as caught:
        run.heartbeat()
    assert caught.value.reason == "authorization"
    assert not (run.directory / "summary.json").exists()
    run.close()


@contextmanager
def pause_failure_latch(method, registrar, arrived, release, *, line):
    monitor = sys.monitoring
    tool = next(value for value in (3, 4) if monitor.get_tool(value) is None)

    def pause(_code, current):
        if threading.current_thread() is registrar and current == line:
            arrived.set()
            assert release.wait(3), "The caller did not release its registrar"

    monitor.use_tool_id(tool, "owned-failure-schedule")
    try:
        monitor.register_callback(tool, monitor.events.LINE, pause)
        monitor.set_local_events(tool, method.__func__.__code__, monitor.events.LINE)
        yield
    finally:
        monitor.free_tool_id(tool)


def test_competing_local_failure_keeps_first_completed_latch(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    active = threading.Event()
    active.set()
    marker_errors = marker_publication_failure(monkeypatch, owner.run, active)
    arrived, release = threading.Event(), threading.Event()
    worker_errors = []

    def actor():
        try:
            owner.run.check_wait(float("nan"))
        except RequestPolicyError as error:
            worker_errors.append(error.reason)

    thread = threading.Thread(target=actor)
    source, first = inspect.getsourcelines(owner.run._mark_failed)
    statement = ast.parse(textwrap.dedent("".join(source))).body[0].body[0]
    if isinstance(statement, ast.If):
        statement = statement.body[0]
    line = first + statement.lineno - 1
    with (
        pytest.raises(RequestPolicyError) as outer,
        owner,
        pause_failure_latch(owner.run._mark_failed, thread, arrived, release, line=line),
    ):
        thread.start()
        try:
            assert arrived.wait(3), "The actor did not reach its first-latch boundary"
            with pytest.raises(RequestPolicyError) as inner:
                owner.run.check_wait(1801)
            assert inner.value.reason == "accounting"
            assert owner.run.snapshot().failure == "deadline"
        finally:
            release.set()
            thread.join(timeout=3)
            assert not thread.is_alive()
        assert owner.run.snapshot().failure == "deadline"
    assert outer.value.reason == "deadline"
    assert worker_errors == ["accounting"]
    assert marker_errors == ["marker", "marker"]
    assert not owner._observer.is_alive()


def test_competing_failure_writes_the_detail_of_the_first_latched_cause(tmp_path):
    run = request_budget.ControlledRun.create(authorization(), tmp_path)
    run.open()
    arrived, release = threading.Event(), threading.Event()

    def actor():
        with pytest.raises(RequestPolicyError):
            run.check_wait(float("nan"))

    thread = threading.Thread(target=actor)
    source, first = inspect.getsourcelines(run._mark_failed)
    attempt = next(
        node
        for node in ast.parse(textwrap.dedent("".join(source))).body[0].body
        if isinstance(node, ast.Try)
    )
    line = first + attempt.body[0].lineno - 1
    with pause_failure_latch(run._mark_failed, thread, arrived, release, line=line):
        thread.start()
        try:
            assert arrived.wait(3), "The actor did not latch its first failure"
            with (
                closing(sqlite3.connect(run.directory / "ledger.sqlite")) as blocker,
                blocker,
                pytest.raises(RequestPolicyError) as inner,
            ):
                blocker.execute("BEGIN IMMEDIATE")
                with run.logical(run.authorization.grants[0]):
                    pass
            assert inner.value.reason == "accounting"
        finally:
            release.set()
            thread.join(timeout=3)
            assert not thread.is_alive()
    assert run.snapshot().failure == "authorization"
    assert run.failure_detail() == {"category": "other"}
    run.close()


def test_marker_interruption_keeps_initiating_close_failure(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    active = threading.Event()
    interruption = KeyboardInterrupt("synthetic marker context interruption")
    marker_errors = marker_publication_failure(
        monkeypatch, owner.run, active, stage="after_close", error=interruption
    )

    def fail_close():
        active.set()
        raise OSError("synthetic initiating close failure")

    monkeypatch.setattr(owner.run, "close", fail_close)
    failure = None
    try:
        with owner:
            pass
    except (RequestPolicyError, BaseExceptionGroup, KeyboardInterrupt) as error:
        failure = error
    errors = failure_leaves(failure)
    assert [type(error) for error in errors] == [RequestPolicyError, KeyboardInterrupt]
    assert errors[0].reason == "accounting"
    assert errors[1] is interruption
    assert marker_errors == ["marker"] and not owner._observer.is_alive()
    assert json.loads((owner.run.directory / "summary.json").read_text())["state"] == "failed"


def test_suspended_closure_cannot_keep_renewing_caller_authority(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    opened, leaving, closing, release = (threading.Event() for _ in range(4))
    outcomes = []
    original_close = owner.run.close

    def suspended_close():
        closing.set()
        assert release.wait(12), "The caller did not release admission closure"
        original_close()

    def control():
        try:
            with owner:
                owner.run.authorize_participant("caller")
                opened.set()
                assert leaving.wait(5), "The caller did not request shutdown"
        except (RequestPolicyError, BaseExceptionGroup) as error:
            outcomes.append(error)

    monkeypatch.setattr(owner.run, "close", suspended_close)
    controller = threading.Thread(target=control)
    controller.start()
    try:
        assert opened.wait(3), "The controller did not open its run"
        caller = request_budget.ControlledRun.attach(
            owner.run.descriptor, authorization(), participant="caller"
        )
        leaving.set()
        assert closing.wait(3), "The controller did not begin closure"
        owner._observer.join(timeout=3)
        assert not owner._observer.is_alive(), "The observer was still renewing the heartbeat"
        with monkeypatch.context() as clock:
            advance_past_heartbeat(clock)
            with (
                pytest.raises(RequestPolicyError) as refused,
                caller.logical(authorization().grants[0]),
            ):
                pass
        assert refused.value.reason == "accounting"
        assert caller.snapshot().logical == 0
    finally:
        leaving.set()
        release.set()
        controller.join(timeout=12)
        if owner._observer.ident is not None:
            owner._observer.join(timeout=3)
        assert not controller.is_alive() and not owner._observer.is_alive()
    assert [error.reason for error in outcomes] == ["accounting"]
    assert owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize("state", ["failed", "completed"])
def test_initial_summary_must_be_incomplete_before_admission(tmp_path, state):
    owner = supervisor(tmp_path)
    path = owner.run.directory / "summary.json"
    value = owner.snapshot() | {"state": state}
    path.write_text(json.dumps(value))
    reader = importlib.import_module("nci_sip_acceptance.request_summary").read_summary
    assert reader(path, run_id=owner.run.descriptor.run_id, policy_sha256="a" * 64) == value
    try:
        with pytest.raises(RequestPolicyError) as caught:
            owner.run.open()
        assert caught.value.reason == "accounting"
        assert owner.run.snapshot().state == "failed"
        assert owner.run.snapshot().logical == 0
    finally:
        owner.run.close()


@pytest.mark.parametrize(
    "enabled,heartbeat",
    [(2, 1.0), (0, 1.0), pytest.param(1.0, 1.0, id="real-discriminator")],
)
def test_matching_identity_cannot_hide_invalid_supervision(tmp_path, enabled, heartbeat):
    run = request_budget.ControlledRun.create(authorization(), tmp_path)
    # Independent wire-format expectation: authorization binding plus compact identity JSON.
    identity = json.dumps([run.descriptor.run_id, run.started, enabled], separators=(",", ":"))
    binding = hashlib.sha256(authorization()._binding() + identity.encode()).digest()
    with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection, connection:
        if type(enabled) is float:
            # Exercise the real storage shape: INTEGER affinity would normalize 1.0 to 1.
            connection.executescript(
                "DROP TABLE supervision;"
                "CREATE TABLE supervision (enabled REAL, heartbeat REAL) STRICT;"
                "INSERT INTO supervision VALUES (NULL, NULL);"
            )
        connection.execute("UPDATE supervision SET enabled=?,heartbeat=?", (enabled, heartbeat))
        connection.execute("UPDATE run SET binding=?", (binding,))
    with pytest.raises(RequestPolicyError) as failure:
        run.snapshot()
    assert failure.value.reason == "accounting"


@pytest.mark.parametrize("fault", ["nonowner", "enabled", "open", "closed", "failed"])
def test_enable_supervision_requires_fresh_controller(tmp_path, fault):
    run = request_budget.ControlledRun.create(authorization(), tmp_path)
    selected = run
    if fault == "nonowner":
        selected = request_budget.ControlledRun(run.descriptor, authorization(), "controller")
    if fault == "enabled":
        run.enable_supervision()
    if fault in ("open", "closed"):
        run.open()
    if fault == "closed":
        run.close()
    if fault == "failed":
        with pytest.raises(RequestPolicyError):
            run.check_wait(0)
    try:
        with pytest.raises(RequestPolicyError) as failure:
            selected.enable_supervision()
        assert failure.value.reason == "authorization"
    finally:
        run.close()


@pytest.mark.parametrize("fault", ["failed", "stale", "closed"])
def test_supervision_entry_rechecks_created_owner(tmp_path, monkeypatch, fault):
    owner = supervisor(tmp_path)
    if fault == "failed":
        with pytest.raises(RequestPolicyError):
            owner.run.check_wait(0)
    if fault == "closed":
        owner.run.close()
    if fault == "stale":
        now = request_budget._clock()
        monkeypatch.setattr(request_budget, "_clock", lambda: now + 7)
    try:
        with pytest.raises(RequestPolicyError) as failure, owner:
            pytest.fail("Invalid created owner entered supervision")
        assert failure.value.reason == ("accounting" if fault == "stale" else "authorization")
        assert not (owner.run.directory / "summary.json").exists()
    finally:
        owner.run.close()


def test_nonowner_created_handle_cannot_own_supervision(tmp_path):
    owner = supervisor(tmp_path)
    other = request_budget.ControlledRun(owner.run.descriptor, authorization(), "controller")
    try:
        with pytest.raises(RequestPolicyError) as failure:
            other.require_supervision_owner()
        assert failure.value.reason == "authorization"
        assert owner.snapshot()["state"] == "incomplete"
    finally:
        owner.run.close()


def test_closed_heartbeat_preserves_completed_record(tmp_path):
    owner = supervisor(tmp_path)
    with owner:
        pass
    before = owner.snapshot()
    path = owner.run.directory / "summary.json"
    contents = path.read_bytes()
    with pytest.raises(RequestPolicyError) as failure:
        owner.run.heartbeat()
    assert failure.value.reason == "closed"
    assert owner.snapshot() == before
    assert path.read_bytes() == contents
    assert not (owner.run.directory / "failed").exists()


def test_unreleased_attempt_refuses_clean_context_return(tmp_path):
    owner = supervisor(tmp_path)
    logical_context = attempt_context = None
    try:
        with pytest.raises(RequestPolicyError) as failure, owner:
            logical_context = owner.run.logical(authorization().grants[0])
            logical = logical_context.__enter__()
            attempt_context = logical.attempt(response_limit=8)
            attempt_context.__enter__()
        assert failure.value.reason == "accounting"
        assert owner.snapshot()["state"] == "failed"
        assert owner.snapshot()["observationComplete"] is False
    finally:
        if attempt_context is not None:
            attempt_context.__exit__(None, None, None)
        if logical_context is not None:
            logical_context.__exit__(None, None, None)


def test_inflight_real_heartbeat_after_closure_preserves_completion(tmp_path, monkeypatch):
    owner = supervisor(tmp_path)
    arrived, release = threading.Event(), threading.Event()
    original_heartbeat, original_join = owner.run.heartbeat, owner._join
    # Keep the production pulse-to-join ratio, with three intervals for each test bound.
    arrival_timeout = 3 * request_supervision.PULSE_SECONDS
    cleanup_timeout = 3 * request_supervision.JOIN_SECONDS

    def paused_heartbeat():
        arrived.set()
        # Admission closes before join releases the pulse; cleanup also releases it on error.
        release.wait()
        original_heartbeat()

    def release_at_join():
        release.set()
        original_join()

    monkeypatch.setattr(owner.run, "heartbeat", paused_heartbeat)
    monkeypatch.setattr(owner, "_join", release_at_join)
    failure = None
    try:
        try:
            with owner:
                assert arrived.wait(arrival_timeout), "Real observer never reached heartbeat"
        except (RequestPolicyError, BaseExceptionGroup) as error:
            failure = error
        assert failure is None
        assert owner.snapshot()["state"] == "completed"
        assert not (owner.run.directory / "failed").exists()
    finally:
        release.set()
        owner._observer.join(timeout=cleanup_timeout)
        assert not owner._observer.is_alive()


@pytest.mark.parametrize("corrupt", [False, True])
def test_terminal_validation_precedes_failure_selection(tmp_path, monkeypatch, corrupt):
    owner = supervisor(tmp_path)
    original_join = owner._join

    def corrupt_after_closure():
        original_join()
        if corrupt:
            with (
                closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as connection,
                connection,
            ):
                connection.execute("UPDATE run SET logical=-1")
        (owner.run.directory / "failed").write_text("transport")

    monkeypatch.setattr(owner, "_join", corrupt_after_closure)
    with pytest.raises((RequestPolicyError, BaseExceptionGroup)) as failure, owner:
        pass
    assert [leaf.reason for leaf in failure_leaves(failure.value)] == (
        ["accounting", "accounting"] if corrupt else ["transport"]
    )
    assert not owner._observer.is_alive()


@pytest.mark.parametrize("error_type", [OSError, RuntimeError], ids=["os", "runtime"])
def test_new_terminal_lookup_errors_are_normalized(tmp_path, monkeypatch, error_type):
    owner = supervisor(tmp_path)
    actual_join, actual_snapshot = owner._join, owner.run.snapshot
    lookup_error = error_type("owned fresh terminal snapshot lookup failure")

    def failed_lookup():
        raise lookup_error

    def join_then_fail_lookup():
        actual_join()
        monkeypatch.setattr(owner.run, "snapshot", failed_lookup)

    monkeypatch.setattr(owner, "_join", join_then_fail_lookup)
    failure = None
    with capture_outward_error() as failure_capture, owner:
        pass
    failure = failure_capture.error
    assert failure is not None
    leaves = failure_leaves(failure)
    assert len(leaves) == OBSERVED_FAILURE_COUNT
    assert all(
        type(error) is RequestPolicyError and error.reason == "accounting" for error in leaves
    )
    assert all(error is not lookup_error for error in leaves)
    assert not owner._observer.is_alive()
    assert actual_snapshot().state == "closed"


def final_errors_after_refused_write(owner, monkeypatch):
    # Keep the real observer parked until stop, so the failing write owns the first reason.
    wait_for_stop = owner._stop.wait
    monkeypatch.setattr(owner._stop, "wait", lambda _interval: wait_for_stop())
    failure = None
    try:
        with (
            owner,
            closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as blocker,
            blocker,
        ):
            blocker.execute("BEGIN IMMEDIATE")
            with monkeypatch.context() as patch:
                # The actual storage conflict proves the note; no elapsed wait is needed here.
                patch.setattr(request_budget, "BUSY_SECONDS", 0.0)
                owner.run.authorize_participant("busy-writer")
    except (RequestPolicyError, MemoryError, BaseExceptionGroup) as error:
        failure = error
    assert failure is not None
    return failure.exceptions if isinstance(failure, BaseExceptionGroup) else (failure,)


def test_busy_admission_reaches_the_final_failure_note(tmp_path, monkeypatch):
    errors = final_errors_after_refused_write(supervisor(tmp_path), monkeypatch)
    notes = [note for error in errors for note in getattr(error, "__notes__", ())]
    prefix = "immediate ledger refusals: "
    refusals = [note for note in notes if note.startswith(prefix)]
    assert len(refusals) == 1, notes
    note = refusals[0]
    records, _, dropped = note.removeprefix(prefix).rpartition(" dropped=")
    (record,) = json.loads(records)
    assert (record["stage"], record["write"], record["caught"], dropped) == (
        "begin",
        True,
        {"category": "sqlite", "sqlite_errorcode": 5, "sqlite_errorname": "SQLITE_BUSY"},
        "0",
    )


def test_note_serialisation_failure_never_replaces_the_refusal(tmp_path, monkeypatch):
    real_json = request_supervision.json

    def dumps(value, *args, **kwargs):
        if isinstance(value, list):
            raise MemoryError("note allocation")
        return real_json.dumps(value, *args, **kwargs)

    monkeypatch.setattr(request_supervision, "json", SimpleNamespace(dumps=dumps))
    errors = final_errors_after_refused_write(supervisor(tmp_path), monkeypatch)
    refusals = [error for error in errors if isinstance(error, RequestPolicyError)]
    assert [error.reason for error in refusals] == ["accounting"]
    assert not any(isinstance(error, MemoryError) for error in errors)
    notes = [note for error in refusals for note in error.__notes__]
    (note,) = [note for note in notes if note.startswith("immediate ledger refusals: ")]
    assert note.rpartition(" dropped=")[2] == "1", note


def test_unreadable_refusal_ledger_never_replaces_the_refusal_and_is_reported(
    tmp_path, monkeypatch
):
    owner = supervisor(tmp_path)

    def unreadable():
        raise MemoryError("snapshot copy")

    monkeypatch.setattr(owner.run, "immediate_refusals", unreadable)
    errors = final_errors_after_refused_write(owner, monkeypatch)
    refusals = [error for error in errors if isinstance(error, RequestPolicyError)]
    assert [error.reason for error in refusals] == ["accounting"]
    notes = [note for error in refusals for note in error.__notes__]
    assert "immediate ledger refusals: [] dropped=unknown" in notes


class UnformattableCount(int):
    def __format__(self, spec):
        raise MemoryError("note formatting")


def unreadable_refusals():
    raise MemoryError("snapshot copy")


def unformattable_refusals():
    return {"records": [], "dropped": UnformattableCount(1)}


@pytest.mark.parametrize(
    "snapshot",
    [None, unreadable_refusals, unformattable_refusals],
    ids=["note", "fallback", "format"],
)
def test_failing_note_sink_never_replaces_the_refusal(tmp_path, monkeypatch, snapshot):
    owner = supervisor(tmp_path)
    if snapshot is not None:
        monkeypatch.setattr(owner.run, "immediate_refusals", snapshot)
    add_note = RequestPolicyError.add_note

    def sink(self, note):
        if note.startswith("immediate ledger refusals: "):
            raise MemoryError("note sink")
        add_note(self, note)

    monkeypatch.setattr(RequestPolicyError, "add_note", sink)
    errors = final_errors_after_refused_write(owner, monkeypatch)
    assert [type(error) for error in errors] == [RequestPolicyError]
    assert errors[0].reason == "accounting"


def test_dropped_only_loss_reaches_the_final_failure_note(tmp_path, monkeypatch):
    class FullList(list):
        def append(self, item):
            raise MemoryError("record storage")

    owner = supervisor(tmp_path)
    monkeypatch.setattr(owner.run, "_refusals", FullList())
    errors = final_errors_after_refused_write(owner, monkeypatch)
    notes = [note for error in errors for note in getattr(error, "__notes__", ())]
    assert "immediate ledger refusals: [] dropped=1" in notes


class PrefixingError(RuntimeError):
    def add_note(self, note):
        super().add_note(f"caller: {note}")


def test_caller_exception_gets_no_note_when_nothing_was_refused(tmp_path):
    original = PrefixingError("caller failure")
    original.add_note("existing")
    with pytest.raises(PrefixingError) as failure, supervisor(tmp_path):
        raise original
    assert failure.value is original
    assert failure.value.__notes__ == ["caller: existing"]
