"""Execution failure and positively settled resource custody are separate outcomes."""

import asyncio
import io
import json
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from typing import get_args

import anyio
import pytest
from mcp.shared.exceptions import MCPError
from outward_error import capture_outward_error
from test_request_stdio import PROCESS_SAFETY_SECONDS, _reap_for_test, _stop_child_for_test
from test_request_supervision import authorization, failure_leaves

from nci_sip_acceptance import request_children, request_stdio
from nci_sip_acceptance.client import open_session
from nci_sip_acceptance.request_stdio import StdioOwner
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.errors import RequestPolicyError
from nci_sip_mcp.validation import PolicyReason

CHILD = """import json,os,signal,sys,time
from pathlib import Path
mode=sys.argv[1]
term={signal.SIGTERM}
gate=sys.argv[2:] if mode=='owner-exit7' and len(sys.argv)==4 else []
if mode=='owner-kill': signal.signal(signal.SIGTERM,signal.SIG_IGN)
if mode=='owner-exit7': signal.signal(signal.SIGTERM,lambda *_:sys.exit(7))
previous=signal.pthread_sigmask(signal.SIG_BLOCK,term) if gate else None
for line in sys.stdin:
    request=json.loads(line)
    if 'id' not in request: continue
    method=request['method']
    if method=='initialize':
        result={'protocolVersion':request['params']['protocolVersion'],'capabilities':{'tools':{}},'serverInfo':{'name':'owned-terminal-child','version':'1'}}
    elif method=='tools/list': result={'tools':[]}
    else: result={}
    print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':result}),flush=True)
if gate:
    descriptor,receipt=gate
    assert os.read(int(descriptor),1)==b'r' and signal.SIGTERM in signal.sigpending()
    Path(receipt).touch()
if mode=='owner-exit7':
    # Give a TERM delivered before wait entry a chance to dispatch between slices.
    while True:
        try:
            time.sleep(0.1)
        finally:
            if previous is not None:
                signal.pthread_sigmask(signal.SIG_SETMASK,previous)
                previous=None
elif mode.startswith('owner-'): signal.pause()
sys.exit(int(mode))
"""

STARTUP_ERROR_CHILD = """import json,sys
for line in sys.stdin:
    request=json.loads(line)
    if 'id' not in request: continue
    if request.get('method')=='initialize':
        error={'code':-32603,'message':'owned initialization refused'}
    else:
        error={'code':-32601,'message':'Method not found'}
    print(json.dumps({'jsonrpc':'2.0','id':request['id'],'error':error}),flush=True)
sys.exit(7)
"""


def _record_finish(resource, monkeypatch):
    outcome = ["not-called"]
    actual_finish = resource.finish

    def finish(deadline):
        try:
            result = actual_finish(deadline)
        except BaseException as error:
            outcome[0] = f"raised:{_type_label(error)}"
            raise
        outcome[0] = "returned"
        return result

    monkeypatch.setattr(resource, "finish", finish)
    monkeypatch.setattr(resource, "finish_outcome", outcome, raising=False)


@pytest.fixture
def terminal_case(tmp_path, monkeypatch):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    resources, waited, closed = [], [], set()
    real_register, real_open = owner.register_completion, anyio.open_process

    def register(resource, **kwargs):
        token = real_register(resource, **kwargs)
        if isinstance(resource, StdioOwner):
            resources.append(resource)
            _record_finish(resource, monkeypatch)
        return token

    async def open_process(*args, **kwargs):
        process = await real_open(*args, **kwargs)
        actual_wait = process.wait

        async def wait():
            code = await actual_wait()
            waited.append(code)
            return code

        try:
            monkeypatch.setattr(process, "wait", wait)
            for name in ("stdin", "stdout", "stderr"):
                stream = getattr(process, name)
                assert stream is not None
                actual_close = stream.aclose

                async def close(operation=actual_close, stream_name=name):
                    await operation()
                    closed.add(stream_name)

                monkeypatch.setattr(stream, "aclose", close)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await process.aclose()
            raise
        return process

    monkeypatch.setattr(owner, "register_completion", register)
    monkeypatch.setattr(anyio, "open_process", open_process)
    try:
        yield owner, resources, waited, closed
    finally:
        for resource in resources:
            _stop_child_for_test(resource)
            if resource.thread.ident is not None:
                resource.thread.join(5)
            assert not resource.thread.is_alive()
            anyio.run(_reap_for_test, resource)


@contextmanager
def _hold_term_through_wait(
    mode: str, receipt: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    if mode != "owner-exit7":
        yield []
        return
    parent, child = socket.socketpair()
    with parent, child, monkeypatch.context() as patches:
        actual_open = anyio.open_process
        child_fd = child.fileno()

        async def open_with_gate(*args, **kwargs):
            process = await actual_open(*args, **kwargs, pass_fds=(child_fd,))
            actual_terminate = process.terminate

            def terminate():
                # The child masks TERM before serving MCP. Release only after the owner's send.
                actual_terminate()
                parent.sendall(b"r")

            patches.setattr(process, "terminate", terminate)
            return process

        patches.setattr(anyio, "open_process", open_with_gate)
        yield [str(child_fd), str(receipt)]


@pytest.mark.parametrize("mode", ["0", "7", "owner-term", "owner-kill", "owner-exit7"])
def test_child_exit_status_preserves_terminal_outcome(terminal_case, mode, tmp_path, monkeypatch):
    owner, resources, waited, closed = terminal_case
    pending = tmp_path / "term-pending"
    unlisted = object()
    listing = unlisted
    outward = None
    with (
        _hold_term_through_wait(mode, pending, monkeypatch) as gate,
        capture_outward_error() as outward_capture,
        owner,
        open_session(
            [sys.executable, "-c", CHILD, mode, *gate], {}, io.StringIO(), timeout=3, owner=owner
        ) as session,
    ):
        listing = session.list_tools()
    outward = outward_capture.error
    assert len(resources) == 1
    resource = resources[0]
    process = resource.process
    assert process is not None
    expected_code = {
        "0": 0,
        "7": 7,
        "owner-term": -signal.SIGTERM,
        "owner-kill": -signal.SIGKILL,
        "owner-exit7": 7,
    }[mode]
    if mode == "owner-exit7":
        assert pending.exists(), "TERM was not confirmed pending before the fixture wait"
    assert process.returncode == expected_code
    assert waited and all(code == expected_code for code in waited)
    assert closed == {"stdin", "stdout", "stderr"}
    assert not resource.thread.is_alive()
    assert [
        (state.open_send_streams, state.open_receive_streams)
        for state in (resource.read.statistics(), resource.write.statistics())
    ] == [(0, 0), (0, 0)]
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert owner.pending_owners == ()
    assert summary["observationComplete"] is True
    assert getattr(listing, "tools", unlisted) == []
    assert summary["state"] == ("failed" if mode in ("7", "owner-exit7") else "completed")
    if mode in ("7", "owner-exit7"):
        assert outward is not None
        assert any(
            isinstance(error, RequestPolicyError) and error.reason == "transport"
            for error in failure_leaves(outward)
        )
    else:
        assert outward is None


@pytest.fixture
def expired_startup(terminal_case, monkeypatch):
    owner, _, _, _ = terminal_case
    acquired, release = threading.Event(), threading.Event()
    now = [time.monotonic()]
    real_open, real_register = anyio.open_process, owner.register_completion

    async def held_open(*args, **kwargs):
        acquired.set()
        # The synchronous caller owns release; wait on its actual cross-thread event.
        assert await anyio.to_thread.run_sync(release.wait, 5)
        return await real_open(*args, **kwargs)

    def register(resource, **kwargs):
        token = real_register(resource, **kwargs)
        if isinstance(resource, StdioOwner):
            actual_start = resource.thread.start

            def start():
                actual_start()
                assert acquired.wait(3), "Actual process acquisition barrier was not reached"
                now[0] += 4  # Model expiration of startup's three-second budget only.

            monkeypatch.setattr(resource.thread, "start", start)
        return token

    # Do not replace the shared time module or the SDK/read-timeout clock.
    monkeypatch.setattr(request_stdio, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(anyio, "open_process", held_open)
    monkeypatch.setattr(owner, "register_completion", register)
    try:
        yield release
    finally:
        release.set()


def test_caught_startup_wait_expiration_terminally_fails_owner(terminal_case, expired_startup):
    owner, resources, waited, closed = terminal_case
    outward, caught, admission = None, None, None
    with capture_outward_error() as outward_capture, owner:
        with (
            pytest.raises((TimeoutError, RequestPolicyError)) as caught,
            open_session(
                [sys.executable, "-c", CHILD, "0"], {}, io.StringIO(), timeout=3, owner=owner
            ),
        ):
            pytest.fail("Expired startup yielded a usable session")
        expired_startup.set()
        assert resources[0].client_ready.result(timeout=3) is not None
        admission = owner.run.snapshot()
    outward = outward_capture.error
    assert len(resources) == 1
    resource = resources[0]
    assert resource.process is not None and resource.process.returncode == 0
    assert waited and all(code == 0 for code in waited)
    assert closed == {"stdin", "stdout", "stderr"}
    assert not resource.thread.is_alive()
    assert [
        (state.open_send_streams, state.open_receive_streams)
        for state in (resource.read.statistics(), resource.write.statistics())
    ] == [(0, 0), (0, 0)]
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert owner.pending_owners == ()
    assert summary["observationComplete"] is True
    assert summary["state"] == "failed"
    assert admission is not None and admission.state == "failed" and admission.failure == "deadline"
    assert caught is not None
    assert isinstance(caught.value, RequestPolicyError) and caught.value.reason == "deadline"
    assert outward is not None
    assert any(error is caught.value for error in failure_leaves(outward))


def test_startup_operation_timeout_preserves_original_event(terminal_case, monkeypatch):
    owner, resources, waited, closed = terminal_case
    original = TimeoutError("Owned acquisition operation timed out")

    async def refuse_acquisition(*_args, **_kwargs):
        raise original

    monkeypatch.setattr(anyio, "open_process", refuse_acquisition)
    opened, caught, outward = False, None, None
    with capture_outward_error() as outward_capture, owner:
        with (
            capture_outward_error() as caught_capture,
            open_session(
                [sys.executable, "-c", CHILD, "0"], {}, io.StringIO(), timeout=3, owner=owner
            ),
        ):
            opened = True
        caught = caught_capture.error
    outward = outward_capture.error
    assert len(resources) == 1
    resource = resources[0]
    assert resource.process is None
    assert waited == [] and closed == set()
    assert not resource.thread.is_alive()
    assert [
        (state.open_send_streams, state.open_receive_streams)
        for state in (resource.read.statistics(), resource.write.statistics())
    ] == [(0, 0), (0, 0)]
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert summary["state"] == "failed" and summary["observationComplete"] is True
    assert owner.pending_owners == ()
    assert owner.run.snapshot().failure == "transport"
    assert opened is False
    assert caught is not None
    caught_leaves = failure_leaves(caught)
    assert len(caught_leaves) == 1 and caught_leaves[0] is original
    assert outward is not None
    assert any(error is original for error in failure_leaves(outward))


def test_caught_sdk_startup_error_survives_later_child_failure(terminal_case):
    owner, resources, waited, closed = terminal_case
    expected_status = 7
    child = STARTUP_ERROR_CHILD
    opened, caught, outward = False, None, None
    with capture_outward_error() as outward_capture, owner:
        with (
            capture_outward_error() as caught_capture,
            open_session([sys.executable, "-c", child], {}, io.StringIO(), timeout=3, owner=owner),
        ):
            opened = True
        caught = caught_capture.error
        resources[0].thread.join(3)
    outward = outward_capture.error
    assert len(resources) == 1
    resource = resources[0]
    assert resource.process is not None and resource.process.returncode == expected_status
    assert waited and all(code == expected_status for code in waited)
    assert closed == {"stdin", "stdout", "stderr"}
    assert not resource.thread.is_alive()
    assert [
        (state.open_send_streams, state.open_receive_streams)
        for state in (resource.read.statistics(), resource.write.statistics())
    ] == [(0, 0), (0, 0)]
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert owner.pending_owners == ()
    assert summary["state"] == "failed" and summary["observationComplete"] is True
    assert opened is False
    assert caught is not None and outward is not None
    causes = [error for error in failure_leaves(caught) if isinstance(error, MCPError)]
    assert len(causes) == 1
    original = causes[0]
    expected_error_code = -32603
    assert original.code == expected_error_code
    assert original.message == "owned initialization refused"
    assert any(error is original for error in failure_leaves(outward))


def test_caught_initialization_error_closes_peer_before_outer_owner_cleanup(
    terminal_case, tmp_path, monkeypatch
):
    owner, _, _, _ = terminal_case
    marker = tmp_path / "peer-eof"
    child = STARTUP_ERROR_CHILD.replace(
        "sys.exit(7)",
        "with open(sys.argv[1], 'wb') as receipt: receipt.write(b'owned EOF\\n')\nsys.exit(7)",
        1,
    )
    acknowledged = threading.Event()
    real_open = anyio.open_process

    async def open_process(*args, **kwargs):
        process = await real_open(*args, **kwargs)
        actual_wait = process.wait

        async def wait():
            code = await actual_wait()
            acknowledged.set()
            return code

        monkeypatch.setattr(process, "wait", wait)
        return process

    monkeypatch.setattr(anyio, "open_process", open_process)
    opened, caught, outward, before_outer, receipt_before_outer = False, None, None, False, None
    with capture_outward_error() as outward_capture, owner:
        with (
            capture_outward_error() as caught_capture,
            open_session(
                [sys.executable, "-c", child, str(marker)],
                {},
                io.StringIO(),
                timeout=3,
                owner=owner,
            ),
        ):
            opened = True
        caught = caught_capture.error
        before_outer = acknowledged.wait(5)
        if before_outer:
            receipt_before_outer = marker.read_bytes()
    outward = outward_capture.error
    _assert_failed_terminal_resources_settled(terminal_case, 7, outward)
    assert opened is False
    assert (before_outer, receipt_before_outer) == (True, b"owned EOF\n")
    assert caught is not None and outward is not None
    causes = [error for error in failure_leaves(caught) if isinstance(error, MCPError)]
    assert len(causes) == 1
    expected_code = -32603
    assert (causes[0].code, causes[0].message) == (expected_code, "owned initialization refused")
    assert any(error is causes[0] for error in failure_leaves(outward))


@pytest.fixture
def held_process_cleanup(terminal_case, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    real_open = anyio.open_process

    async def open_process(*args, **kwargs):
        process = await real_open(*args, **kwargs)
        actual_wait = process.wait

        async def wait():
            entered.set()
            if not await anyio.to_thread.run_sync(release.wait, 8):
                raise TimeoutError("Owned process-wait barrier was not released")
            return await actual_wait()

        monkeypatch.setattr(process, "wait", wait)
        return process

    monkeypatch.setattr(anyio, "open_process", open_process)
    try:
        yield entered, release
    finally:
        release.set()


class PrivateWaitError(Exception):
    """Test-only wait failure whose message must never reach a diagnostic."""


PRIVATE_TEXT = "private-sentinel /home/private/key=hunter2"


# Closed set of exception classes a diagnostic may name; anything else is "unknown", so a
# dynamically named class cannot carry private text into an assertion message.
DIAGNOSTIC_TYPES = {
    cls: cls.__name__
    for cls in (
        ExceptionGroup,
        BaseExceptionGroup,
        RequestPolicyError,
        PrivateWaitError,
        LookupError,
    )
}


def _type_label(error):
    return DIAGNOSTIC_TYPES.get(type(error), "unknown")


def _label(error):
    if not isinstance(error, RequestPolicyError):
        return _type_label(error)
    reason = error.reason if error.reason in get_args(PolicyReason.__value__) else "unknown"
    return f"{_type_label(error)}:{reason}"


def _labels(errors):
    return ",".join(_label(leaf) for error in errors for leaf in failure_leaves(error))


def _outward_label(outward):
    if not isinstance(outward, BaseExceptionGroup):
        return "None" if outward is None else _label(outward)
    return f"{_type_label(outward)}({_labels([outward])})"


def _terminal_diagnostics(case, outward):
    # Fixed type labels, flags and validated policy reasons only: never messages, reprs or paths.
    try:
        _owner, resources, waited, _closed = case
        resource = resources[0]
        settled = (
            f"waited={resource.waited} process_closed={resource.process_closed} "
            f"streams_closed={resource.closed == {'stdin', 'stdout', 'stderr'}} "
            f"endpoints_closed={resource.endpoints_closed} "
            f"process_present={resource.process is not None}"
        )
        errors = _labels(resource.errors)
        return (
            f"diagnostics: outward={_outward_label(outward)}; errors=[{errors}]; "
            f"settled_inputs: {settled}; fixture_waits={len(waited)}; "
            f"thread_alive={resource.thread.is_alive()}; finish={resource.finish_outcome[0]}; "
            f"pending=[{','.join(case[0].pending_owners)}]"
        )
    except Exception:  # noqa: BLE001 - a failed diagnostic read must never replace the assertion.
        return "diagnostics: unavailable"


def _assert_failed_terminal_resources_settled(case, expected_status, outward=None):
    owner, resources, waited, closed = case
    assert len(resources) == 1
    resource = resources[0]
    assert resource.process is not None and resource.process.returncode == expected_status
    assert waited and all(code == expected_status for code in waited)
    assert closed == {"stdin", "stdout", "stderr"}
    assert not resource.thread.is_alive()
    assert [
        (state.open_send_streams, state.open_receive_streams)
        for state in (resource.read.statistics(), resource.write.statistics())
    ] == [(0, 0), (0, 0)]
    assert owner.pending_owners == (), _terminal_diagnostics(case, outward)
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert (summary["state"], summary["observationComplete"]) == ("failed", True)


def _pending_owner_failure(terminal_case, monkeypatch, fault):
    owner, resources, waited, closed = terminal_case
    real_open, raised = anyio.open_process, []

    async def open_process(*args, **kwargs):
        process = await real_open(*args, **kwargs)
        actual_wait = process.wait

        async def wait():
            code = await actual_wait()
            if not raised:
                raised.append(True)
                raise fault
            return code

        monkeypatch.setattr(process, "wait", wait)
        return process

    monkeypatch.setattr(anyio, "open_process", open_process)
    outward = None
    with (
        capture_outward_error() as outward_capture,
        owner,
        open_session([sys.executable, "-c", CHILD, "0"], {}, io.StringIO(), timeout=3, owner=owner),
    ):
        pass
    outward = outward_capture.error
    resource = resources[0]
    assert raised == [True] and isinstance(outward, BaseExceptionGroup)
    assert owner.pending_owners == (resource.name,)
    assert resource.process.returncode == 0 and set(waited) == {0}
    assert closed == {"stdin", "stdout", "stderr"} and not resource.thread.is_alive()
    with pytest.raises(AssertionError) as failure:
        _assert_failed_terminal_resources_settled(terminal_case, 0, outward)
    message = str(failure.value)
    return message, resource, waited


def test_pending_owner_failure_reports_sanitized_settlement_state(terminal_case, monkeypatch):
    message, resource, waited = _pending_owner_failure(
        terminal_case, monkeypatch, PrivateWaitError(PRIVATE_TEXT)
    )
    assert PRIVATE_TEXT not in message and "hunter2" not in message
    assert (
        "diagnostics: outward=ExceptionGroup(PrivateWaitError); errors=[PrivateWaitError]; "
        "settled_inputs: waited=True process_closed=True streams_closed=True "
        f"endpoints_closed=True process_present=True; fixture_waits={len(waited)}; "
        "thread_alive=False; finish=raised:ExceptionGroup; "
        f"pending=[{resource.name}]"
    ) in message


def test_pending_owner_failure_never_names_an_unknown_exception_class(terminal_case, monkeypatch):
    private_class = type("PrivateClassName_hunter2", (Exception,), {})
    message, resource, waited = _pending_owner_failure(
        terminal_case, monkeypatch, private_class(PRIVATE_TEXT)
    )
    assert "PrivateClassName" not in message and "hunter2" not in message
    assert (
        "diagnostics: outward=ExceptionGroup(unknown); errors=[unknown]; "
        "settled_inputs: waited=True process_closed=True streams_closed=True "
        f"endpoints_closed=True process_present=True; fixture_waits={len(waited)}; "
        "thread_alive=False; finish=raised:ExceptionGroup; "
        f"pending=[{resource.name}]"
    ) in message


def test_grouped_resource_errors_report_their_leaf_reasons():
    grouped = ExceptionGroup(
        "private group message", [RequestPolicyError("accounting"), LookupError(PRIVATE_TEXT)]
    )
    resource = SimpleNamespace(
        waited=False,
        process_closed=False,
        closed=set(),
        endpoints_closed=False,
        process=None,
        errors=[grouped],
        thread=SimpleNamespace(is_alive=lambda: False),
        finish_outcome=["not-called"],
    )
    owner = SimpleNamespace(pending_owners=())
    assert _terminal_diagnostics((owner, [resource], [], set()), None) == (
        "diagnostics: outward=None; errors=[RequestPolicyError:accounting,LookupError]; "
        "settled_inputs: waited=False process_closed=False streams_closed=False "
        "endpoints_closed=False process_present=False; fixture_waits=0; "
        "thread_alive=False; finish=not-called; pending=[]"
    )


def test_finish_recording_keeps_result_and_exception_through_other_wrappers(monkeypatch):
    returned, failure = object(), LookupError(PRIVATE_TEXT)
    behaviours = [lambda _deadline: returned, lambda _deadline: (_ for _ in ()).throw(failure)]
    for behaviour in behaviours:
        resource = SimpleNamespace(finish=behaviour)
        _record_finish(resource, monkeypatch)
        recorded = resource.finish
        outer_calls = []

        def outer(deadline, inner=recorded, calls=outer_calls):
            calls.append(deadline)
            return inner(deadline)

        monkeypatch.setattr(resource, "finish", outer)
        try:
            result = resource.finish("deadline")
            error = None
        except LookupError as caught:
            result, error = None, caught
        assert outer_calls == ["deadline"]
        if error is None:
            assert (result, resource.finish_outcome) == (returned, ["returned"])
        else:
            assert (result, error, resource.finish_outcome) == (
                None,
                failure,
                ["raised:LookupError"],
            )


def test_unreadable_diagnostics_do_not_replace_the_pending_owner_assertion():
    owner = SimpleNamespace(pending_owners=("controlled-stdio",))
    with pytest.raises(AssertionError) as failure:
        assert owner.pending_owners == (), _terminal_diagnostics((owner, [], [], set()), None)
    assert str(failure.value).startswith("diagnostics: unavailable")


def test_diagnostic_labels_use_only_validated_policy_reasons():
    invalid = RequestPolicyError("accounting")
    invalid.reason = PRIVATE_TEXT
    assert _label(RequestPolicyError("closed")) == "RequestPolicyError:closed"
    assert _label(invalid) == "RequestPolicyError:unknown"
    assert _outward_label(None) == "None"
    assert _outward_label(LookupError(PRIVATE_TEXT)) == "LookupError"


def test_sdk_startup_error_is_delivered_while_process_cleanup_is_held(
    terminal_case, held_process_cleanup
):
    owner, resources, _, _ = terminal_case
    entered, release = held_process_cleanup
    finished = threading.Event()
    opened, errors = [], []

    def connect():
        try:
            with (
                capture_outward_error(errors),
                open_session(
                    [sys.executable, "-c", STARTUP_ERROR_CHILD],
                    {},
                    io.StringIO(),
                    timeout=3,
                    owner=owner,
                ),
            ):
                opened.append(True)
        finally:
            finished.set()

    caller = threading.Thread(target=connect, name="owned-startup-error-caller")
    cleanup_seen, delivered, held, producer_alive, outward = False, False, False, False, None
    try:
        with capture_outward_error() as outward_capture, owner:
            caller.start()
            cleanup_seen = entered.wait(2)
            delivered = finished.wait(5)
            held = not release.is_set()
            producer_alive = resources[0].thread.is_alive()
            release.set()
            caller.join(3)
        outward = outward_capture.error
        _assert_failed_terminal_resources_settled(terminal_case, 7, outward)
        assert (cleanup_seen, delivered, held, producer_alive) == (True, True, True, True)
        assert not caller.is_alive() and opened == []
        assert len(errors) == 1 and outward is not None
        causes = [error for error in failure_leaves(errors[0]) if isinstance(error, MCPError)]
        assert len(causes) == 1
        expected_code = -32603
        assert (causes[0].code, causes[0].message) == (
            expected_code,
            "owned initialization refused",
        )
        assert any(error is causes[0] for error in failure_leaves(outward))
    finally:
        release.set()
        if caller.ident is not None:
            caller.join(6)
        assert not caller.is_alive()


@pytest.fixture
def _sdk_marker_schedule(terminal_case, monkeypatch, request):
    if not request.param:
        yield
        return
    owner, _, _, _ = terminal_case
    created, release = threading.Event(), threading.Event()
    actual_open, actual_register, actual_cleanup = (
        Path.open,
        owner.register_completion,
        owner._cleanup,
    )

    @contextmanager
    def held_marker(stream):
        with stream:
            created.set()
            assert release.wait(PROCESS_SAFETY_SECONDS)
            yield stream

    def open_marker(path, mode="r", *args, **kwargs):
        stream = actual_open(path, mode, *args, **kwargs)
        return (
            held_marker(stream)
            if path == owner.run.directory / "failed" and mode == "x"
            else stream
        )

    def register(resource, **kwargs):
        token = actual_register(resource, **kwargs)
        if isinstance(resource, StdioOwner):
            actual_finish = resource.finish

            def finish(deadline):
                release.set()
                return actual_finish(deadline)

            monkeypatch.setattr(resource, "finish", finish)
        return token

    def cleanup(errors, *, terminal):
        try:
            assert created.wait(PROCESS_SAFETY_SECONDS)
            return actual_cleanup(errors, terminal=terminal)
        finally:
            release.set()

    monkeypatch.setattr(Path, "open", open_marker)
    monkeypatch.setattr(owner, "register_completion", register)
    monkeypatch.setattr(owner, "_cleanup", cleanup)
    try:
        yield
    finally:
        release.set()


@pytest.mark.parametrize(
    "_sdk_marker_schedule", [False, True], indirect=True, ids=["immediate-marker", "delayed-marker"]
)
def test_sdk_exit_failure_after_ready_preserves_original_event(
    terminal_case, monkeypatch, _sdk_marker_schedule
):
    owner, _, _, _ = terminal_case
    original = LookupError("Owned SDK exit failed after readiness")
    completed = threading.Event()
    actual_exit = request_stdio.Client.__aexit__

    async def exit_client(self, *exception):
        await actual_exit(self, *exception)
        completed.set()
        raise original

    monkeypatch.setattr(request_stdio.Client, "__aexit__", exit_client)
    unlisted = object()
    listing, exit_seen, outward = unlisted, False, None
    with capture_outward_error() as outward_capture, owner:
        with open_session(
            [sys.executable, "-c", CHILD, "0"], {}, io.StringIO(), timeout=3, owner=owner
        ) as session:
            listing = session.list_tools()
        exit_seen = completed.wait(3)
    outward = outward_capture.error
    _assert_failed_terminal_resources_settled(terminal_case, 0, outward)
    assert getattr(listing, "tools", unlisted) == []
    assert exit_seen
    assert outward is not None
    assert any(error is original for error in failure_leaves(outward)), outward
    assert sum(error is original for error in failure_leaves(outward)) == 1


@pytest.fixture
def runner_socket_close_failure(terminal_case, monkeypatch):
    _owner, resources, _waited, _closed = terminal_case
    original = OSError("Owned runner self-pipe close failed")
    loops, observations = [], []
    actual_loop, actual_close = asyncio.events.new_event_loop, socket.socket.close

    def create_loop():
        loop = actual_loop()
        if resources and threading.current_thread() is resources[0].thread:
            loops.append((loop, loop._csock))
        return loop

    def close(stream):
        actual_close(stream)
        if (
            loops
            and stream is loops[0][1]
            and threading.current_thread() is resources[0].thread
            and not observations
        ):
            resource = resources[0]
            observations.append(
                (resource.client_ready.done(), resource.process.returncode, resource._settled())
            )
            raise original

    monkeypatch.setattr(asyncio.events, "new_event_loop", create_loop)
    monkeypatch.setattr(socket.socket, "close", close)
    try:
        yield original, observations
    finally:
        # The real socket closed before its documented error; finish this owned loop's residue.
        for loop, _stream in loops:
            for stream in (loop._ssock, loop._csock):
                if stream is not None:
                    actual_close(stream)
            asyncio.BaseEventLoop.close(loop)
            if loop._selector is not None:
                loop._selector.close()
                loop._selector = None


def test_real_runner_socket_close_failure_preserves_terminal_event(
    terminal_case, runner_socket_close_failure
):
    owner, resources, _waited, _closed = terminal_case
    original, observations = runner_socket_close_failure
    listing, outward = None, None
    with (
        capture_outward_error() as outward_capture,
        owner,
        open_session(
            [sys.executable, "-c", CHILD, "0"], {}, io.StringIO(), timeout=3, owner=owner
        ) as session,
    ):
        listing = session.list_tools()
    outward = outward_capture.error
    assert listing is not None and listing.tools == []
    assert observations == [(True, 0, True)]
    assert outward is not None
    assert sum(error is original for error in failure_leaves(outward)) == 1
    _assert_failed_terminal_resources_settled(terminal_case, 0, outward)
    assert not resources[0].thread.is_alive()
    with pytest.raises(RequestPolicyError) as refused:
        owner.run.timeout(1)
    assert refused.value.reason == "closed"


def test_sdk_exit_error_during_owner_cleanup_preserves_original_event(terminal_case, monkeypatch):
    owner, _, _, _ = terminal_case
    original = LookupError("Owned SDK exit failed during owner cleanup")
    wait_entered, sdk_ready = threading.Event(), threading.Event()
    real_open, actual_exit = anyio.open_process, request_stdio.Client.__aexit__
    delegated_exits, returned_statuses = [], []

    async def open_process(*args, **kwargs):
        process = await real_open(*args, **kwargs)
        actual_wait = process.wait

        async def wait():
            wait_entered.set()
            code = await actual_wait()
            if not await anyio.to_thread.run_sync(sdk_ready.wait, 5):
                raise TimeoutError("Owned SDK-exit barrier was not released")
            returned_statuses.append(code)
            return code

        monkeypatch.setattr(process, "wait", wait)
        return process

    async def exit_client(self, *exception):
        await actual_exit(self, *exception)
        delegated_exits.append(True)
        if not await anyio.to_thread.run_sync(wait_entered.wait, 3):
            raise TimeoutError("Actual process wait did not begin during cleanup")
        sdk_ready.set()
        raise original

    monkeypatch.setattr(anyio, "open_process", open_process)
    monkeypatch.setattr(request_stdio.Client, "__aexit__", exit_client)
    unlisted = object()
    listing, outward = unlisted, None
    try:
        with (
            capture_outward_error() as outward_capture,
            owner,
            open_session(
                [sys.executable, "-c", CHILD, "7"], {}, io.StringIO(), timeout=3, owner=owner
            ) as session,
        ):
            listing = session.list_tools()
        outward = outward_capture.error
        _assert_failed_terminal_resources_settled(terminal_case, 7, outward)
        assert getattr(listing, "tools", unlisted) == []
        assert delegated_exits == [True]
        assert wait_entered.is_set() and sdk_ready.is_set()
        expected_status = 7
        assert returned_statuses and set(returned_statuses) == {expected_status}
        assert outward is not None
        assert any(error is original for error in failure_leaves(outward))
    finally:
        # Release only the test-owned wait barrier; actual resource fallback belongs to the fixture.
        sdk_ready.set()


def test_interrupted_transport_stop_still_exits_the_open_sdk_context(terminal_case, monkeypatch):
    owner, resources, _, _ = terminal_case
    interrupt = KeyboardInterrupt("transport stop interrupted")
    caller_ready, leave_session, interrupted = (threading.Event() for _ in range(3))
    outcome = Queue()
    caller_failures = []
    actual_exit = request_stdio.Client.__aexit__

    async def exit_client(self, *exception):
        await actual_exit(self, *exception)
        outcome.put("SDK exit finished")

    def caller():
        with (
            capture_outward_error(caller_failures),
            open_session(
                [sys.executable, "-c", CHILD, "0"], {}, io.StringIO(), timeout=5, owner=owner
            ) as session,
        ):
            assert session.list_tools().tools == []
            caller_ready.set()
            assert leave_session.wait(PROCESS_SAFETY_SECONDS)

    def arm_interrupt(resource):
        stop = resource._stop.set
        client_stopped = resource._client_stop.is_set

        def stop_transport():
            monkeypatch.setattr(resource._stop, "set", stop)
            interrupted.set()
            raise interrupt

        def client_status():
            # A pre-interrupt stop sample must not count as a post-interrupt poll.
            after_interrupt = interrupted.is_set()
            stopping = client_stopped()
            if after_interrupt and not stopping:
                outcome.put("SDK polled again")
            return stopping

        monkeypatch.setattr(resource._stop, "set", stop_transport)
        monkeypatch.setattr(resource._client_stop, "is_set", client_status)

    monkeypatch.setattr(request_stdio.Client, "__aexit__", exit_client)
    thread = threading.Thread(target=caller, name="open-stdio-caller")
    try:
        with capture_outward_error() as captured, owner:
            thread.start()
            assert caller_ready.wait(PROCESS_SAFETY_SECONDS), caller_failures
            arm_interrupt(resources[0])
        assert outcome.get(timeout=PROCESS_SAFETY_SECONDS) == "SDK exit finished"
        assert thread.is_alive() and not leave_session.is_set()
        assert failure_leaves(captured.error) == [interrupt]
        assert owner.pending_owners == (resources[0].name,)
        assert owner.snapshot()["observationComplete"] is False
    finally:
        leave_session.set()
        for resource in resources:
            resource._client_stop.set()
            resource._stop.set()
        if thread.ident is not None:
            thread.join(PROCESS_SAFETY_SECONDS)
        assert not thread.is_alive()
    assert caller_failures == []


def test_exited_process_late_signal_does_not_poison_settled_retry(terminal_case, monkeypatch):
    # Individual finish retry only, not public controller recovery or a token reset.
    owner, resources, waited, closed = terminal_case
    original = LookupError("Owned SDK exit ends the actual transport event loop")
    loop_exited, release = threading.Event(), threading.Event()
    clock, actual_run, actual_exit = [time.monotonic()], anyio.run, request_stdio.Client.__aexit__
    monkeypatch.setattr(request_children, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def exit_client(self, *exception):
        await actual_exit(self, *exception)
        raise original

    def run(function, *args, **kwargs):
        try:
            return actual_run(function, *args, **kwargs)
        finally:
            if isinstance(getattr(function, "__self__", None), StdioOwner):
                # The event loop/tasks really ended; only the owning OS thread is held.
                loop_exited.set()
                release.wait(8)

    monkeypatch.setattr(request_stdio.Client, "__aexit__", exit_client)
    monkeypatch.setattr(anyio, "run", run)
    unlisted = object()
    listing, seen, outward, deadline = unlisted, False, None, None
    try:
        with capture_outward_error() as outward_capture, owner:
            deadline = owner.cleanup_deadline()
            with open_session(
                [sys.executable, "-c", CHILD, "0"], {}, io.StringIO(), timeout=3, owner=owner
            ) as session:
                listing = session.list_tools()
            seen = loop_exited.wait(5)
            clock[0] += request_children.CLEANUP_SECONDS + 1
        outward = outward_capture.error
        assert (seen, getattr(listing, "tools", unlisted)) == (True, [])
        assert len(resources) == 1
        resource = resources[0]
        assert resource.process is not None
        assert (resource.process.returncode, resource.thread.is_alive()) == (0, True)
        assert (set(waited), closed) == ({0}, {"stdin", "stdout", "stderr"})
        assert [
            (state.open_send_streams, state.open_receive_streams)
            for state in (resource.read.statistics(), resource.write.statistics())
        ] == [(0, 0), (0, 0)]
        assert owner.pending_owners == (resource.name,)
        summary = owner.snapshot()
        assert (summary["state"], summary["observationComplete"]) == ("failed", False)
        assert owner.cleanup_deadline() is deadline
        assert deadline.remaining() == 0
        assert outward is not None
        assert any(error is original for error in failure_leaves(outward))
    finally:
        # Release only after the actual alive-thread/pending-token observations.
        release.set()
        if owner._observer.ident is not None:
            owner._observer.join(3)
        assert not owner._observer.is_alive()
    _assert_same_deadline_component_retry(resource, deadline)


def _assert_same_deadline_component_retry(resource, deadline):
    """Assert individual owner settlement, without recovering controller custody or run status."""
    resource.thread.join(3)
    assert not resource.thread.is_alive()
    retry_failure = None
    with capture_outward_error() as retry_capture:
        resource.finish(deadline)
    retry_failure = retry_capture.error
    assert retry_failure is None
    assert resource.process.returncode == 0
    assert not resource.thread.is_alive()
    assert (
        resource.read.statistics().open_send_streams,
        resource.read.statistics().open_receive_streams,
    ) == (0, 0)


@pytest.mark.skipif(
    not all(hasattr(os, name) for name in ("waitid", "WNOWAIT", "CLD_KILLED")),
    reason="Owns the POSIX non-consuming child termination receipt",
)
def test_outside_cleanup_kills_child_before_transport_loop_resumes(terminal_case, monkeypatch):
    owner, resources, _, _ = terminal_case
    held, release, terminated = threading.Event(), threading.Event(), threading.Event()
    clock, receipts, errors = [time.monotonic()], [], []
    actual_exit = request_stdio.Client.__aexit__
    monkeypatch.setattr(request_children, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def exit_client(self, *exception):
        held.set()
        release.wait(8)
        await actual_exit(self, *exception)

    def observe_exit():
        try:
            with capture_outward_error(errors):
                receipts.append(
                    os.waitid(os.P_PID, resources[0].process.pid, os.WEXITED | os.WNOWAIT)
                )
        finally:
            terminated.set()

    monkeypatch.setattr(request_stdio.Client, "__aexit__", exit_client)
    witness = threading.Thread(target=observe_exit, name="owned-nonconsuming-child-exit-witness")
    unlisted = object()
    listing, hold_seen, killed_before_release, failure = unlisted, False, False, None
    try:
        with capture_outward_error() as failure_capture, owner:
            owner.cleanup_deadline()
            with open_session(
                [sys.executable, "-c", CHILD, "owner-kill"],
                {},
                io.StringIO(),
                timeout=3,
                owner=owner,
            ) as session:
                listing = session.list_tools()
            hold_seen = held.wait(3)
            witness.start()
            clock[0] += request_children.CLEANUP_SECONDS + 1
        failure = failure_capture.error
        killed_before_release = terminated.wait(2)
        assert (hold_seen, getattr(listing, "tools", unlisted), release.is_set()) == (
            True,
            [],
            False,
        )
        assert killed_before_release
        assert errors == [] and len(receipts) == 1
        assert [(receipt.si_pid, receipt.si_code, receipt.si_status) for receipt in receipts] == [
            (resources[0].process.pid, os.CLD_KILLED, signal.SIGKILL)
        ]
        assert (resources[0].thread.is_alive(), owner.pending_owners) == (
            True,
            (resources[0].name,),
        )
        summary = owner.snapshot()
        assert (summary["state"], summary["observationComplete"]) == ("failed", False)
        assert failure is not None
        assert any(
            isinstance(error, RequestPolicyError) and error.reason == "accounting"
            for error in failure_leaves(failure)
        )
    finally:
        # A later fallback kill cannot repair the pre-release termination observation.
        if resources:
            _stop_child_for_test(resources[0])
        release.set()
        if witness.ident is not None:
            witness.join(3)
        assert not witness.is_alive()
