"""An explicit controlled session owns its actual child beyond the client's context."""

import io
import json
import signal
import sys
import threading
import time
import traceback
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from anyio.streams.buffered import BufferedByteReceiveStream
from outward_error import capture_outward_error
from test_request_supervision import authorization, failure_leaves

from nci_sip_acceptance import request_children, request_stdio
from nci_sip_acceptance.client import open_session
from nci_sip_acceptance.request_authorization import Authorization, Limits, RequestGrant
from nci_sip_acceptance.request_children import CleanupDeadline
from nci_sip_acceptance.request_stdio import StderrTransfer, StdioOwner
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.errors import RequestPolicyError

# Deadlock protection for fixture phases, not a startup or production cleanup deadline.
PROCESS_SAFETY_SECONDS = 30


def _stop_child_for_test(resource):
    """End only the acquired child; never certify production completion."""
    process = resource.process
    if process is not None and process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()


async def _reap_for_test(resource):
    """After production returns, independently prevent an orphan without repairing its proof."""
    _stop_child_for_test(resource)
    process = resource.process
    if process is not None:
        # Actual-parent wait supplies the receipt even if the stop raced natural exit.
        with anyio.fail_after(PROCESS_SAFETY_SECONDS):
            await process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    await stream.aclose()
    # These are this implementation's owned in-memory handles, not SDK private handles.
    for stream in (resource.read, resource.write, resource._read_send, resource._write_receive):
        await stream.aclose()


def _ready_process_handoff(monkeypatch):
    original_open = anyio.open_process

    async def open_ready(*args, **kwargs):
        process = await original_open(*args, **kwargs)
        try:
            assert process.stdout is not None
            with anyio.fail_after(PROCESS_SAFETY_SECONDS):
                marker = await BufferedByteReceiveStream(process.stdout).receive_exactly(5)
                assert marker == b"ready"
            return process
        except BaseException:
            with anyio.CancelScope(shield=True):
                with suppress(ProcessLookupError):
                    process.kill()
                with anyio.fail_after(PROCESS_SAFETY_SECONDS):
                    await process.wait()
                    await process.aclose()
            raise

    monkeypatch.setattr(anyio, "open_process", open_ready)


def test_failure_before_process_acquisition_closes_actual_endpoints(tmp_path, monkeypatch):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    resource = StdioOwner(owner, [sys.executable, "-c", "pass"], {}, io.StringIO())
    initiating = FileNotFoundError("owned acquisition failure")

    async def refuse_acquisition(*_args, **_kwargs):
        raise initiating

    monkeypatch.setattr(anyio, "open_process", refuse_acquisition)
    outward = None
    try:
        with capture_outward_error() as outward_capture, owner:
            owner.register_completion(resource, participant="stdio")
            resource.thread.start()
            resource.thread.join(2)
        outward = outward_capture.error
        assert not resource.thread.is_alive()
        assert failure_leaves(resource.initiating) == [initiating]
        assert resource.process is None
        assert resource.waited is False
        assert resource.process_closed is False
        assert [
            (state.open_send_streams, state.open_receive_streams)
            for state in (resource.read.statistics(), resource.write.statistics())
        ] == [(0, 0), (0, 0)]
        summary = json.loads((owner.run.directory / "summary.json").read_text())
        assert summary["state"] == "failed"
        assert summary["observationComplete"] is True
        assert outward is not None
        leaves = failure_leaves(outward)
        assert len(leaves) == 1 and leaves[0] is initiating
    finally:
        resource.thread.join(2)
        assert not resource.thread.is_alive()
        anyio.run(_reap_for_test, resource)


def test_missing_executable_is_reported_once_by_the_public_controlled_session(tmp_path):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    missing = tmp_path / "nonexistent-owned-executable"
    assert not missing.exists()
    with (
        pytest.raises(BaseException) as outward,
        owner,
        open_session([str(missing)], {}, io.StringIO(), timeout=0.2, owner=owner),
    ):
        raise AssertionError("a nonexistent executable yielded a session")
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert summary["state"] == "failed"
    assert summary["observationComplete"] is True
    assert owner.pending_owners == ()
    assert list(map(type, failure_leaves(outward.value))) == [FileNotFoundError]


def test_sealed_controller_refuses_the_actual_offer_and_returns_creator_custody(
    tmp_path, monkeypatch
):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    offered, release = threading.Event(), threading.Event()
    resources, failures = [], []
    register = owner.register_completion
    marker = tmp_path / "child-started"
    stream = (tmp_path / "stderr.log").open("w")
    transfer = StderrTransfer(stream)

    def hold_offer(resource, **options):
        resources.append(resource)
        offered.set()
        assert release.wait(2), "creator was not released after controller closure"
        return register(resource, **options)

    def caller():
        with (
            capture_outward_error(failures),
            open_session(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path;Path(__import__('sys').argv[1]).touch()",
                    str(marker),
                ],
                {},
                stream,
                timeout=0.2,
                owner=owner,
                stderr_transfer=transfer,
            ),
        ):
            raise AssertionError("a sealed controller yielded a session")

    actor = threading.Thread(target=caller, name="owned-refused-offer")
    monkeypatch.setattr(owner, "register_completion", hold_offer)
    try:
        with owner:
            actor.start()
            assert offered.wait(2)
        assert owner.run.snapshot().state == "closed"
        release.set()
        actor.join(3)
        assert not actor.is_alive()
        assert list(map(type, failures)) == [RequestPolicyError]
        assert failures[0].reason == "authorization"
        assert len(resources) == 1
        resource = resources[0]
        assert resource.thread.ident is None and resource.process is None
        assert not marker.exists()
        assert not transfer.accepted and not stream.closed
        assert owner.pending_owners == ()
        assert [
            (s.open_send_streams, s.open_receive_streams)
            for s in (resource.read.statistics(), resource.write.statistics())
        ] == [(0, 0), (0, 0)]
    finally:
        release.set()
        for resource in resources:
            resource._stop.set()
            if resource.thread.ident is not None:
                resource.thread.join(5)
            assert not resource.thread.is_alive()
            anyio.run(_reap_for_test, resource)
        if actor.ident is not None:
            actor.join(3)
        assert not actor.is_alive()
        stream.close()


def test_acquisition_and_endpoint_shutdown_failures_remain_distinct(tmp_path, monkeypatch):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    resource = StdioOwner(owner, [str(tmp_path / "missing")], {}, io.StringIO())
    cleanup = LookupError("owned endpoint cleanup failure")

    async def close_endpoints(_deadline):
        raise cleanup

    monkeypatch.setattr(resource, "_close_endpoints", close_endpoints)
    try:
        with pytest.raises(BaseExceptionGroup) as outward, owner:
            owner.register_completion(resource, participant="stdio")
            resource.thread.start()
            resource.portal_ready.result(timeout=3)
        assert not resource.thread.is_alive()
        assert resource.process is None
        assert owner.pending_owners == (resource.name,)
        summary = json.loads((owner.run.directory / "summary.json").read_text())
        assert (summary["state"], summary["observationComplete"]) == ("failed", False)
        assert [
            (s.open_send_streams, s.open_receive_streams)
            for s in (resource.read.statistics(), resource.write.statistics())
        ] == [(1, 1), (1, 1)]
        leaves = failure_leaves(outward.value)
        assert list(map(type, leaves)) == [FileNotFoundError, LookupError]
        assert leaves[1] is cleanup
    finally:
        resource.thread.join(3)
        assert not resource.thread.is_alive()
        anyio.run(_reap_for_test, resource)


def test_real_sdk_session_keeps_completion_pending_until_external_cleanup(tmp_path):
    replies = tmp_path / "replies.json"
    replies.write_text(
        json.dumps([{"tool": "owned", "arguments": {"value": "input"}, "result": {"ok": True}}])
    )
    command = [
        sys.executable,
        str(Path(__file__).with_name("live_content_server.py")),
        str(replies),
    ]
    authorization = Authorization(
        (RequestGrant("GET", "http://127.0.0.1:9/unused", ()),), Limits(), "a" * 64
    )
    owner = SupervisedRun.create(authorization, tmp_path / "run")
    errors = io.StringIO()
    with owner:
        try:
            with open_session(command, {}, errlog=errors, owner=owner) as session:
                observed = {
                    "lists": [[tool.name for tool in session.list_tools().tools] for _ in range(2)],
                    "call": session.call_tool("owned", {"value": "input"}).structured_content,
                }
                assert owner.snapshot()["observationComplete"] is False
            assert owner.snapshot()["observationComplete"] is False
        except TypeError as error:
            # The real entry's refusal is an observable failed session, including absence.
            observed = {"entry_error": str(error)}
        assert observed == {"lists": [["owned"], ["owned"]], "call": {"ok": True}}
    summary = json.loads((owner.run.directory / "summary.json").read_text())
    assert summary["state"] == "completed" and summary["observationComplete"] is True
    assert not errors.closed


@pytest.mark.parametrize(
    ("ready", "expected_status"),
    [(True, 0), (False, -signal.SIGTERM)],
    ids=["ready-cooperative-eof", "unready-forced-termination"],
)
def test_cancel_at_first_owned_handle_settles_before_independent_fallback(
    tmp_path, monkeypatch, ready, expected_status
):
    owner = SupervisedRun.create(
        Authorization((RequestGrant("GET", "http://127.0.0.1:9/unused", ()),), Limits(), "a" * 64),
        tmp_path / "run",
    )
    if ready:
        # Finish startup before handoff; cancellation still precedes the owner's I/O setup.
        _ready_process_handoff(monkeypatch)
    program = (
        "import os; os.write(1,b'ready');\nwhile os.read(0,65536): pass\nos._exit(0)"
        if ready
        else "import threading; threading.Event().wait()"
    )
    resource = StdioOwner(
        owner,
        [sys.executable, "-I", "-S", "-c", program],
        {},
        io.StringIO(),
    )
    control, observed = {}, {}
    original_run = anyio.run

    def guarded_run(function):
        async def guarded():
            with anyio.CancelScope() as scope:
                control["scope"] = scope
                try:
                    with capture_outward_error() as cancellation_capture:
                        await function()
                    if cancellation_capture.error is not None:
                        control["cancelled"] = cancellation_capture.error
                finally:
                    with anyio.CancelScope(shield=True):
                        process = resource.process
                        if process is not None:
                            # Capture actual owner settlement before independent fallback.
                            observed.update(
                                returncode=process.returncode,
                                waited=resource.waited,
                                closed=frozenset(resource.closed),
                            )
                        await _reap_for_test(resource)
            if "cancelled" in control:
                raise control["cancelled"]

        return original_run(guarded)

    async def cancel_at_owned_handle(_portal):
        assert resource.process is not None
        control["scope"].cancel()
        await anyio.lowlevel.checkpoint()

    monkeypatch.setattr(anyio, "run", guarded_run)
    monkeypatch.setattr(resource, "_io_scope", cancel_at_owned_handle)
    outward = None
    try:
        with capture_outward_error() as outward_capture, owner:
            owner.register_completion(resource, participant="stdio")
            resource.thread.start()
            resource.thread.join(3 * PROCESS_SAFETY_SECONDS)
            assert not resource.thread.is_alive()
        outward = outward_capture.error
    finally:
        _stop_child_for_test(resource)
        resource.thread.join(3 * PROCESS_SAFETY_SECONDS)
        assert not resource.thread.is_alive()
    assert observed == {
        "returncode": expected_status,
        "waited": True,
        "closed": frozenset({"stdin", "stdout", "stderr"}),
    }
    assert outward is control["cancelled"]
    assert owner.snapshot()["state"] == "failed" and owner.pending_owners == ()


def record_thread_join(monkeypatch, thread, joins):
    actual_join = thread.join

    def observe(timeout=None):
        joins.append(timeout)
        actual_join(timeout=timeout)

    monkeypatch.setattr(thread, "join", observe)


def test_held_stderr_sink_cannot_block_finish_scheduling_past_shared_deadline(
    tmp_path, monkeypatch
):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    class HeldSink(io.StringIO):
        def write(self, text):
            entered.set()
            release.wait()
            return super().write(text)

    controller = SupervisedRun.create(
        Authorization((RequestGrant("GET", "http://127.0.0.1:9/unused", ()),), Limits(), "a" * 64),
        tmp_path / "run",
    )
    resource = StdioOwner(
        controller,
        [
            sys.executable,
            "-c",
            'import sys;sys.stderr.write("held\\n");sys.stderr.flush();sys.stdin.buffer.read()',
        ],
        {},
        HeldSink(),
    )
    original_run = anyio.run

    def guarded_run(function):
        async def guarded():
            try:
                await function()
            finally:
                with anyio.CancelScope(shield=True):
                    await _reap_for_test(resource)

        return original_run(guarded)

    monkeypatch.setattr(anyio, "run", guarded_run)
    failures = []
    joins = []
    deadline = None
    blocked_stack = ""

    def finish():
        try:
            with monkeypatch.context() as observing, capture_outward_error(failures):
                record_thread_join(observing, resource.thread, joins)
                resource.finish(deadline)
        finally:
            finished.set()

    finisher = threading.Thread(target=finish, name="owned-stdio-deadline-probe")
    resource.thread.start()
    try:
        resource.portal_ready.result(timeout=3)
        assert entered.wait(3), "real child did not reach the owned sink"
        deadline = CleanupDeadline(0.0)  # The observed holder outlives this deadline.
        finisher.start()
        returned = finished.wait(PROCESS_SAFETY_SECONDS)
        if not returned:
            frame = sys._current_frames().get(finisher.ident)
            if frame is not None:
                blocked_stack = "".join(traceback.format_stack(frame))
    finally:
        release.set()
        # returned/blocked_stack were observed before this independent test cleanup.
        _stop_child_for_test(resource)
        if finisher.ident is not None:
            finisher.join(5)
        threading.Thread.join(resource.thread, 5)
    assert not finisher.is_alive() and not resource.thread.is_alive()
    assert resource.process.returncode is not None
    assert returned, "finish blocked in portal scheduling beyond shared deadline\n" + blocked_stack
    assert failures, "unproved blocked cleanup cannot report settlement"
    assert joins == [0.0]


def _has_live_callers(calls):
    return any(call.thread.is_alive() for call in calls)


@pytest.mark.parametrize("held_after_portal_exit", [False, True])
def test_rpc_timeout_retains_actual_caller_until_outside_cleanup(
    tmp_path, monkeypatch, held_after_portal_exit
):
    replies = tmp_path / "replies.json"
    replies.write_text("[]")
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    entered, release = threading.Event(), threading.Event()

    def held_schedule():
        entered.set()
        release.wait()

    async def immediate():
        return "ready"

    async def pending():
        entered.set()
        await anyio.sleep_forever()

    resource, timeout = None, None
    before_cleanup = {}
    try:
        with (
            monkeypatch.context() as cleanup,
            pytest.raises(BaseException) as outward,
            owner,
            open_session(
                [
                    sys.executable,
                    str(Path(__file__).with_name("live_content_server.py")),
                    str(replies),
                ],
                {},
                errlog=io.StringIO(),
                owner=owner,
            ) as session,
        ):
            resource = session._resource
            assert session._call(immediate) == "ready"
            with monkeypatch.context() as waiting:
                rpc_waits = expire_rpc_result_after_start(waiting, entered)
                with pytest.raises(RequestPolicyError) as timeout:
                    resource.call(held_schedule) if held_after_portal_exit else session._call(
                        pending
                    )
            before_cleanup["deadline"] = (entered.is_set(), timeout.value.reason)
            calls = tuple(owner_ for owner_, _ in resource._calls._owners.values())
            before_cleanup["callerAlive"] = _has_live_callers(calls)
            before_cleanup["observationComplete"] = owner.snapshot()["observationComplete"]
            if held_after_portal_exit:
                expire_after_portal_exit(cleanup, resource, calls, held_schedule)
        assert timeout is not None, failure_leaves(outward.value)
        assert before_cleanup == {
            "deadline": (True, "deadline"),
            "callerAlive": True,
            "observationComplete": False,
        }
        assert_rpc_outward(
            outward.value, timeout.value, held_after_portal_exit, rpc_waits, resource.read_seconds
        )
        assert owner.pending_owners == ((resource.name,) if held_after_portal_exit else ())
        assert owner.snapshot()["observationComplete"] is (not held_after_portal_exit)
        assert owner.snapshot()["state"] == "failed"
        assert not resource.thread.is_alive()
        assert _has_live_callers(calls) is held_after_portal_exit
        assert resource.waited and resource.closed == {"stdin", "stdout", "stderr"}
    finally:
        release.set()
        if resource is not None:
            _stop_child_for_test(resource)
            for call, _ in resource._calls._owners.values():
                if call.thread.ident is not None:
                    call.thread.join(5)
                assert not call.thread.is_alive()
            resource._stop.set()
            resource._client_stop.set()
            resource.thread.join(5)
            assert not resource.thread.is_alive()
            anyio.run(_reap_for_test, resource)


def assert_rpc_outward(error, timeout, held_after_portal_exit, rpc_waits, read_seconds):
    leaves = failure_leaves(error)
    assert timeout in leaves
    cleanup = [leaf for leaf in leaves if leaf is not timeout]
    assert all(type(leaf) is RequestPolicyError for leaf in cleanup), cleanup
    assert [leaf.reason for leaf in cleanup] == (["accounting"] if held_after_portal_exit else [])
    ((wait, pending),) = rpc_waits
    assert wait is not None and 0 < wait <= read_seconds
    assert pending


def expire_rpc_result_after_start(monkeypatch, entered):
    actual_start = request_stdio._PortalCall.start
    waits = []

    def start(call):
        actual_start(call)

        def expired(timeout=None):
            assert entered.wait(PROCESS_SAFETY_SECONDS), "RPC never reached its held operation"
            waits.append((timeout, not call.result.done()))
            raise TimeoutError

        monkeypatch.setattr(call.result, "result", expired)

    monkeypatch.setattr(request_stdio._PortalCall, "start", start)
    return waits


def expire_after_portal_exit(monkeypatch, resource, calls, operation):
    caller = next(call.thread for call in calls if call.operation is operation)
    deadline = resource.controller.cleanup_deadline()

    def clock():
        # Allow normal portal teardown before expiring the distinct caller's join.
        return time.monotonic() if resource.thread.is_alive() else deadline.end

    def expired(timeout=None):
        assert timeout == 0 and caller.is_alive()

    monkeypatch.setattr(request_children, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(caller, "join", expired)


def test_transferred_stderr_file_remains_open_until_actual_outside_cleanup(tmp_path):
    replies = tmp_path / "replies.json"
    replies.write_text("[]")
    command = [
        sys.executable,
        str(Path(__file__).with_name("live_content_server.py")),
        str(replies),
    ]
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    errlog = (tmp_path / "stderr.log").open("w", encoding="utf-8")
    try:
        with owner:
            observed = None
            try:
                transfer = request_stdio.StderrTransfer(errlog)
                with open_session(
                    command, {}, errlog, owner=owner, stderr_transfer=transfer
                ) as session:
                    assert not errlog.closed
                    observed = [tool.name for tool in session.list_tools().tools]
            except (AttributeError, TypeError) as error:
                observed = {"entry_error": str(error)}
            assert observed == []
            assert not errlog.closed
        assert errlog.closed
        assert owner.pending_owners == () and owner.snapshot()["state"] == "completed"
    finally:
        errlog.close()
