"""A pipe-close failure cannot erase the initiating event or certify completion."""

import asyncio
import io
import os
import subprocess
import sys
import threading
import time
from contextlib import suppress
from types import SimpleNamespace

import anyio
import pytest
from outward_error import capture_outward_error
from test_request_stdio import _reap_for_test, _stop_child_for_test
from test_request_supervision import authorization, failure_leaves

from nci_sip_acceptance import request_children
from nci_sip_acceptance.client import open_session
from nci_sip_acceptance.request_stdio import EXIT_SECONDS, StderrTransfer, StdioOwner
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.errors import RequestPolicyError


async def cancel_owned_read(*_args):
    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    await anyio.lowlevel.checkpoint()
    raise AssertionError("owned read task did not cancel")


def test_cleanup_during_pending_acquisition_retains_policy_failure_and_custody(
    tmp_path, monkeypatch
):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    resource = StdioOwner(
        owner, [sys.executable, "-c", "import sys;sys.stdin.buffer.read()"], {}, io.StringIO()
    )
    entered, release, acquired = threading.Event(), threading.Event(), threading.Event()
    clock, processes = [time.monotonic()], []
    real_open = anyio.open_process
    monkeypatch.setattr(request_children, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def held_open(*args, **kwargs):
        entered.set()
        if not await anyio.to_thread.run_sync(release.wait, 5):
            raise TimeoutError("Owned acquisition barrier was not released")
        process = await real_open(*args, **kwargs)
        processes.append(process)
        acquired.set()
        return process

    monkeypatch.setattr(anyio, "open_process", held_open)
    failure, deadline, original_end, reached = None, None, None, False
    try:
        with capture_outward_error() as failure_capture, owner:
            owner.register_completion(resource, participant="stdio")
            deadline = owner.cleanup_deadline()
            original_end = deadline.end
            resource.thread.start()
            reached = entered.wait(2)
            clock[0] += request_children.CLEANUP_SECONDS + 1
        failure = failure_capture.error
        assert reached
        assert (resource.process, resource.thread.is_alive()) == (None, True)
        assert owner.pending_owners == (resource.name,)
        summary = owner.snapshot()
        assert (summary["state"], summary["observationComplete"]) == ("failed", False)
        assert failure is not None
        leaves = failure_leaves(failure)
        assert {type(error) for error in leaves} == {RequestPolicyError}
        assert {error.reason for error in leaves} == {"accounting"}
        assert owner.cleanup_deadline() is deadline
        assert (deadline.end, deadline.remaining()) == (original_end, 0)
    finally:
        # All incomplete-custody observations precede this independent acquisition/reap.
        release.set()
        if resource.thread.ident is not None:
            assert acquired.wait(3), "Released acquisition did not provide its owned process"
            with suppress(ProcessLookupError):
                processes[0].kill()
            resource.thread.join(5)
            assert not resource.thread.is_alive()
        anyio.run(_reap_for_test, resource)
        if owner._observer.ident is not None:
            owner._observer.join(3)
        assert not owner._observer.is_alive()


@pytest.mark.parametrize(
    "fault", ["stdin", "stdout", "stderr", "utf8", "broken-stdin", "cancel-read"]
)
def test_real_pipe_failures_preserve_the_original_error_and_actual_custody(
    tmp_path, monkeypatch, fault
):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    script = {
        "utf8": (
            "import sys;sys.stdout.buffer.write(b'\\xff\\n');"
            "sys.stdout.buffer.flush();sys.stdin.buffer.read()"
        ),
        "broken-stdin": (
            "import os,threading; os.close(0); os.write(1,b'x'); threading.Event().wait()"
        ),
    }.get(fault, "import sys;sys.stdin.buffer.read()")
    resource = StdioOwner(owner, [sys.executable, "-c", script], {}, io.StringIO())
    original_open, spontaneous_exit, missing = (
        anyio.open_process,
        True,
        fault in ("stdin", "stdout", "stderr"),
    )
    initiated, original_initiate = threading.Event(), resource._initiate

    def initiate(error):
        original_initiate(error)
        initiated.set()

    async def open_process(*args, **options):
        assert [options[name] for name in ("stdin", "stdout", "stderr")] == [subprocess.PIPE] * 3
        if missing:
            options[fault] = subprocess.DEVNULL  # Real nullable handle; faulted PIPE postcondition.
        process = await original_open(*args, **options)
        if fault == "broken-stdin":
            await closed_stdin_ready(process)
        elif fault == "cancel-read":
            monkeypatch.setattr(process.stdout, "receive", cancel_owned_read)
        return process

    monkeypatch.setattr(anyio, "open_process", open_process)
    monkeypatch.setattr(resource, "_initiate", initiate)
    try:
        with (
            pytest.raises(
                (RequestPolicyError, UnicodeDecodeError, asyncio.CancelledError, BaseExceptionGroup)
            ) as outward,
            owner,
        ):
            owner.register_completion(resource, participant="stdio")
            resource.thread.start()
            initiated.wait(2)  # Synchronize only; assert the actual outward contract below.
            if fault not in ("broken-stdin", "cancel-read"):
                resource.thread.join(5)
                spontaneous_exit = not resource.thread.is_alive()
        assert owner.pending_owners == ((resource.name,) if missing else ())
        assert owner.snapshot()["state"] == "failed"
        assert owner.snapshot()["observationComplete"] is (not missing)
        assert type(resource.process.returncode) is int
        assert resource.waited
        assert resource.process_closed
        assert [
            (s.open_send_streams, s.open_receive_streams)
            for s in (resource.read.statistics(), resource.write.statistics())
        ] == [(0, 0), (0, 0)]
        assert spontaneous_exit, "unexpected pipe failure left its actual transport thread alive"
        leaves = failure_leaves(outward.value)
        expected_type = {"utf8": UnicodeDecodeError, "cancel-read": asyncio.CancelledError}.get(
            fault, RequestPolicyError
        )
        # Missing handles fail both the initial pipe contract and the actual close attempt.
        assert list(map(type, leaves)) == [expected_type] * (2 if missing else 1)
        if expected_type is RequestPolicyError:
            assert [error.reason for error in leaves] == (
                ["accounting", "accounting"] if missing else ["transport"]
            )
    finally:
        resource._stop.set()
        _stop_child_for_test(resource)
        resource.thread.join(5)
        assert not resource.thread.is_alive()
        anyio.run(_reap_for_test, resource)


async def closed_stdin_ready(process):
    try:
        with anyio.fail_after(5):
            assert await process.stdout.receive(1) == b"x"
    except BaseException:
        # Until open_process returns, the test owns this handle.
        with anyio.CancelScope(shield=True):
            with suppress(ProcessLookupError):
                process.kill()
            await process.aclose()
        raise


@pytest.fixture
def decoder_release_pipe():
    reader, writer = os.pipe()
    try:
        yield reader, writer
    finally:
        os.close(writer)
        os.close(reader)


@pytest.mark.parametrize("caller_failure", [False, True])
def test_late_decode_failure_is_preserved_beside_the_callers_error(
    tmp_path, monkeypatch, caller_failure, decoder_release_pipe
):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    reader, writer = decoder_release_pipe
    script = (
        "import os,sys;sys.stdin.buffer.read();"
        "sys.stdout.buffer.write(b'\\xff\\n');sys.stdout.buffer.flush();"
        "assert os.read(int(sys.argv[1]),1)==b'x'"
    )
    resource = StdioOwner(owner, [sys.executable, "-c", script, str(reader)], {}, io.StringIO())
    original_stdout, real_open = resource._stdout, anyio.open_process
    initiating = LookupError("owned caller failure")

    async def open_process(*args, **options):
        return await real_open(*args, pass_fds=(reader,), **options)

    async def stdout():
        try:
            await original_stdout()
        finally:
            os.write(writer, b"x")  # The decoder has unwound; the child can exit.

    monkeypatch.setattr(anyio, "open_process", open_process)
    monkeypatch.setattr(resource, "_stdout", stdout)
    try:
        with pytest.raises(BaseException) as outward, owner:
            owner.register_completion(resource, participant="stdio")
            resource.thread.start()
            resource.portal_ready.result(timeout=3)
            if caller_failure:
                raise initiating
        assert owner.snapshot()["state"] == "failed"
        assert owner.snapshot()["observationComplete"] is True
        assert owner.pending_owners == ()
        assert type(resource.process.returncode) is int
        assert resource.waited and resource.process_closed
        assert resource.closed == {"stdin", "stdout", "stderr"}
        assert [
            (s.open_send_streams, s.open_receive_streams)
            for s in (resource.read.statistics(), resource.write.statistics())
        ] == [(0, 0), (0, 0)]
        leaves = failure_leaves(outward.value)
        assert list(map(type, leaves)) == (
            [LookupError, UnicodeDecodeError] if caller_failure else [UnicodeDecodeError]
        )
        if caller_failure:
            assert leaves[0] is initiating
    finally:
        resource._stop.set()
        _stop_child_for_test(resource)
        resource.thread.join(5)
        assert not resource.thread.is_alive()
        anyio.run(_reap_for_test, resource)


def test_accepted_thread_start_failure_retains_each_resource_until_fallback(tmp_path, monkeypatch):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    initiating = RuntimeError("owned stdio thread start failure")
    original_register, resources = owner.register_completion, []
    marker = tmp_path / "child-started"
    stream = (tmp_path / "stderr.log").open("w")
    transfer = StderrTransfer(stream)

    def refuse_start():
        raise initiating

    def register(resource, **options):
        token = original_register(resource, **options)
        if isinstance(resource, StdioOwner):
            resources.append(resource)
            monkeypatch.setattr(resource.thread, "start", refuse_start)
        return token

    monkeypatch.setattr(owner, "register_completion", register)
    outward = None
    try:
        try:
            with (
                owner,
                open_session(
                    [
                        sys.executable,
                        "-c",
                        "from pathlib import Path;Path(__import__('sys').argv[1]).touch()",
                        str(marker),
                    ],
                    {},
                    stream,
                    timeout=1,
                    owner=owner,
                    stderr_transfer=transfer,
                ),
            ):
                raise AssertionError("failed thread yielded a session")
        except Exception as error:  # noqa: BLE001 - preserve initiating and cleanup outcomes.
            outward = error
        resource = resources[0]
        leaves = failure_leaves(outward)
        assert leaves[0] is initiating
        assert list(map(type, leaves)) == [RuntimeError, RequestPolicyError, RequestPolicyError]
        assert [error.reason for error in leaves[1:]] == ["accounting", "accounting"]
        assert owner.pending_owners == (resource.name, transfer.name)
        assert resource.process is None
        assert resource.thread.ident is None
        assert not marker.exists()
        assert [
            (s.open_send_streams, s.open_receive_streams)
            for s in (resource.read.statistics(), resource.write.statistics())
        ] == [(1, 1), (1, 1)]
        assert transfer.accepted
        assert not transfer.closed
        assert not stream.closed
        assert owner.snapshot()["state"] == "failed"
        assert owner.snapshot()["observationComplete"] is False
    finally:
        for resource in resources:
            anyio.run(_reap_for_test, resource)
        stream.close()


@pytest.mark.parametrize("after_close", [False, True, pytest.param(None, id="missing-stream")])
def test_failed_pipe_close_preserves_initiating_and_cleanup_failures(
    tmp_path, monkeypatch, after_close
):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    sink = io.StringIO()
    resource = StdioOwner(
        owner, [sys.executable, "-c", "import sys;sys.stdin.buffer.read()"], {}, sink
    )
    initiating = LookupError("owned initiating event")
    close, original_run = resource._close, anyio.run
    observed = {}

    if after_close is None:
        original_open = anyio.open_process

        async def missing_stdin(*args, **options):
            assert [options[name] for name in ("stdin", "stdout", "stderr")] == [
                subprocess.PIPE,
                subprocess.PIPE,
                subprocess.PIPE,
            ]
            # Fault the acquisition postcondition with a real nullable Process handle.
            return await original_open(*args, **(options | {"stdin": subprocess.DEVNULL}))

        monkeypatch.setattr(anyio, "open_process", missing_stdin)

    async def fail_after_spawn(_portal):
        raise initiating

    async def failed_close(name):
        if name == "stdin" and after_close is not None:
            if after_close:
                await close(name)
            raise OSError("owned close failure")
        await close(name)

    def guarded_run(function):
        async def guarded():
            try:
                await function()
            finally:
                observed.update(waited=resource.waited, closed=frozenset(resource.closed))
                with anyio.CancelScope(shield=True):
                    await _reap_for_test(resource)

        return original_run(guarded)

    monkeypatch.setattr(resource, "_io_scope", fail_after_spawn)
    monkeypatch.setattr(resource, "_close", failed_close)
    monkeypatch.setattr(anyio, "run", guarded_run)
    try:
        with pytest.raises(BaseExceptionGroup) as outward, owner:
            owner.register_completion(resource, participant="stdio")
            resource.thread.start()
            resource.portal_ready.result(timeout=3)
        leaves = failure_leaves(outward.value)
        assert leaves[0] is initiating
        assert (resource.process.stdin is None) is (after_close is None)
        assert any(
            isinstance(error, RequestPolicyError) and error.reason == "accounting"
            for error in leaves
        )
        assert observed == {
            "waited": True,
            "closed": frozenset(
                {"stdin", "stdout", "stderr"} if after_close else {"stdout", "stderr"}
            ),
        }
        assert owner.pending_owners == (resource.name,)
        assert owner.snapshot()["state"] == "failed" and not owner.snapshot()["observationComplete"]
        assert not sink.closed
    finally:
        resource._stop.set()
        _stop_child_for_test(resource)
        resource.thread.join(5)
        assert not resource.thread.is_alive()


@pytest.fixture
def cleanup_case(tmp_path, monkeypatch, fault):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    script = (
        "import threading; threading.Event().wait()"
        if fault == "signal"
        else "import sys; sys.stdin.buffer.read()"
    )
    resource = StdioOwner(owner, [sys.executable, "-c", script], {}, io.StringIO())
    initiating, cleanup = LookupError("owned initiating event"), LookupError("owned cleanup event")
    opened, closed, admission = anyio.open_process, resource._close, owner._close_admission
    attempted = set()
    exit_waits = []

    async def open_process(*args, **options):
        process = await opened(*args, **options)
        wait = process.wait

        async def failed_wait():
            if "wait" not in attempted:
                attempted.add("wait")
                raise cleanup
            return await wait()

        def failed_signal():
            raise OSError("owned signal failure")

        if fault == "wait":
            monkeypatch.setattr(process, "wait", failed_wait)
        if fault == "signal":
            monkeypatch.setattr(process, "terminate", failed_signal)
            expire_signal_waits(monkeypatch, process, wait, exit_waits)
        return process

    async def fail_after_spawn(_portal):
        raise initiating

    async def close(name):
        await closed(name)
        if fault == "close" and name == "stdin":
            raise cleanup

    def close_admission():
        admission()
        if fault == "admission" and "admission" not in attempted:
            attempted.add("admission")
            raise cleanup

    monkeypatch.setattr(anyio, "open_process", open_process)
    monkeypatch.setattr(resource, "_io_scope", fail_after_spawn)
    monkeypatch.setattr(resource, "_close", close)
    monkeypatch.setattr(owner, "_close_admission", close_admission)
    try:
        yield owner, resource, initiating, cleanup, exit_waits
    finally:
        resource._stop.set()
        _stop_child_for_test(resource)
        resource.thread.join(5)
        assert not resource.thread.is_alive()
        anyio.run(_reap_for_test, resource)


def expire_signal_waits(monkeypatch, process, wait, exit_waits):
    kill = process.kill

    async def pending():
        remaining = anyio.current_effective_deadline() - anyio.current_time()
        exit_waits.append((remaining, process.returncode))
        raise TimeoutError

    def send_kill():
        monkeypatch.setattr(process, "wait", wait)
        kill()

    monkeypatch.setattr(process, "wait", pending)
    monkeypatch.setattr(process, "kill", send_kill)


@pytest.mark.parametrize("fault", ["close", "wait", "signal", "admission"])
def test_cleanup_operation_failures_preserve_their_actual_result(cleanup_case, fault):
    owner, resource, initiating, cleanup, exit_waits = cleanup_case
    with pytest.raises(BaseExceptionGroup) as outward, owner:
        owner.register_completion(resource, participant="stdio")
        resource.thread.start()
        resource.portal_ready.result(timeout=3)
    assert not resource.thread.is_alive()
    assert type(resource.process.returncode) is int
    assert resource.waited and resource.process_closed
    assert resource.closed == {"stdin", "stdout", "stderr"}
    assert [
        (s.open_send_streams, s.open_receive_streams)
        for s in (resource.read.statistics(), resource.write.statistics())
    ] == [(0, 0), (0, 0)]
    assert owner.pending_owners == (resource.name,)
    assert (owner.snapshot()["state"], owner.snapshot()["observationComplete"]) == ("failed", False)
    leaves = failure_leaves(outward.value)
    assert list(map(type, leaves)) == [
        LookupError,
        RequestPolicyError if fault == "signal" else LookupError,
    ]
    assert leaves[0] is initiating
    if fault == "signal":
        assert leaves[1].reason == "accounting"
        assert [code for _, code in exit_waits] == [None, None]
        assert all(0 < remaining <= EXIT_SECONDS for remaining, _ in exit_waits)
    else:
        assert leaves[1] is cleanup


def observe_backpressure(monkeypatch, stream):
    backpressure = anyio.Event()
    send_nowait = stream.send_nowait

    def observed_send_nowait(message):
        try:
            send_nowait(message)
        except anyio.WouldBlock:
            backpressure.set()
            raise

    async def wait_for_backpressure():
        with anyio.fail_after(5):
            await backpressure.wait()
        # The rendezvous send registers before yielding to this waiter.
        assert stream.statistics().tasks_waiting_send == 1

    monkeypatch.setattr(stream, "send_nowait", observed_send_nowait)
    return wait_for_backpressure


def test_actual_stdout_backpressure_cannot_extend_the_shared_cleanup_deadline(
    tmp_path, monkeypatch
):
    owner, marker = (
        SupervisedRun.create(authorization(), tmp_path / "run"),
        tmp_path / "all-output-written",
    )
    script = (
        "import sys;from pathlib import Path;"
        'sys.stdout.buffer.write(b\'{"jsonrpc":"2.0","id":7,"result":{}}\\n\'*100000);'
        "sys.stdout.buffer.flush();Path(sys.argv[1]).touch()"
    )
    resource = StdioOwner(owner, [sys.executable, "-c", script, str(marker)], {}, io.StringIO())
    original_run, original_open, process_close_returned, observed, actual_close = (
        anyio.run,
        anyio.open_process,
        threading.Event(),
        {},
        {},
    )

    async def open_process(*args, **kwargs):
        process = await original_open(*args, **kwargs)
        close = process.aclose
        actual_close["operation"] = close

        async def close_process():
            await close()
            process_close_returned.set()

        monkeypatch.setattr(process, "aclose", close_process)
        return process

    async def held_consumer(_seconds):
        await anyio.sleep_forever()

    def guarded_run(function):
        async def guarded():
            try:
                await function()
            finally:
                observed["process_close_returned"] = process_close_returned.is_set()
                with anyio.CancelScope(shield=True):
                    await _reap_for_test(resource)
                    await actual_close["operation"]()

        return original_run(guarded)

    monkeypatch.setattr(resource, "_client", held_consumer)
    wait_for_backpressure = observe_backpressure(monkeypatch, resource._read_send)
    monkeypatch.setattr(anyio, "run", guarded_run)
    monkeypatch.setattr(anyio, "open_process", open_process)
    try:
        with monkeypatch.context() as clock, pytest.raises(BaseExceptionGroup), owner:
            owner.register_completion(resource, participant="stdio")
            resource.thread.start()
            portal = resource.portal_ready.result(timeout=3)
            portal.call(wait_for_backpressure)
            assert not marker.exists() and resource.process.returncode is None
            deadline = owner.cleanup_deadline()
            clock.setattr(request_children, "time", SimpleNamespace(monotonic=lambda: deadline.end))
        assert owner.pending_owners == (resource.name,)
        assert owner.snapshot()["state"] == "failed" and not owner.snapshot()["observationComplete"]
    finally:
        resource._stop.set()
        # Deadline/refusal observations above precede this independent child stop.
        _stop_child_for_test(resource)
        resource.thread.join(5)
        assert not resource.thread.is_alive()
        assert resource.process.returncode is not None
    assert observed["process_close_returned"] is True


@pytest.fixture
def partial_enrollment_case(tmp_path, monkeypatch):
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    resource = StdioOwner(
        owner, [sys.executable, "-c", "import sys;sys.stdin.buffer.read()"], {}, io.StringIO()
    )
    allocation_error = MemoryError("owned simulated task allocation refusal")
    created, waited, closed = set(), [], set()
    real_open, real_factory, original_io = (
        anyio.open_process,
        anyio.create_task_group,
        resource._io_scope,
    )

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
            # The observer owns this handle until it returns it to production.
            with anyio.CancelScope(shield=True):
                await process.aclose()
            raise
        return process

    def create_group():
        group = real_factory()
        actual_start = group.start_soon

        def start(function, *args, **kwargs):
            if created:
                raise allocation_error
            before = asyncio.all_tasks()
            result = actual_start(function, *args, **kwargs)
            created.update(asyncio.all_tasks() - before)
            return result

        monkeypatch.setattr(group, "start_soon", start)
        return group

    async def io_scope(portal):
        with monkeypatch.context() as scoped:
            scoped.setattr(anyio, "create_task_group", create_group)
            await original_io(portal)

    monkeypatch.setattr(anyio, "open_process", open_process)
    monkeypatch.setattr(resource, "_io_scope", io_scope)
    try:
        yield owner, resource, allocation_error, created, waited, closed
    finally:
        _stop_child_for_test(resource)
        if resource.thread.ident is not None:
            resource.thread.join(5)
        assert not resource.thread.is_alive()
        anyio.run(_reap_for_test, resource)


def test_partial_task_enrollment_failure_releases_actually_settled_custody(
    partial_enrollment_case,
):
    owner, resource, allocation_error, created, waited, closed = partial_enrollment_case
    with pytest.raises(BaseExceptionGroup) as outward, owner:
        owner.register_completion(resource, participant="stdio")
        resource.thread.start()
        resource.portal_ready.result(timeout=3)
    assert any(error is allocation_error for error in failure_leaves(outward.value))
    assert created
    assert all(task.done() for task in created)
    assert not resource.thread.is_alive()
    process = resource.process
    assert process is not None
    assert type(process.returncode) is int
    assert waited
    assert all(code == process.returncode for code in waited)
    assert closed == {"stdin", "stdout", "stderr"}
    states = (resource.read.statistics(), resource.write.statistics())
    assert [(state.open_send_streams, state.open_receive_streams) for state in states] == [
        (0, 0),
        (0, 0),
    ]
    summary = owner.snapshot()
    assert summary["state"] == "failed"
    assert owner.pending_owners == ()
    assert summary["observationComplete"] is True
