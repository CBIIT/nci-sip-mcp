"""The creator/retained-owner boundary survives refusal and uncertain close completion."""

import io
import sys
import threading
import time
from dataclasses import dataclass
from typing import TextIO

import pytest
from outward_error import capture_outward_error
from test_request_supervision import authorization, failure_leaves

from nci_sip_acceptance.client import open_session
from nci_sip_acceptance.request_children import CLEANUP_SECONDS, CleanupDeadline
from nci_sip_acceptance.request_stdio import StderrTransfer, _PortalCall
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.errors import RequestPolicyError


@pytest.mark.parametrize("boundary", ["closed", "sealed"])
def test_refusal_before_acceptance_keeps_creator_custody(tmp_path, boundary):
    stream = (tmp_path / "stderr.log").open("w")
    transfer = StderrTransfer(stream)
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    try:
        with owner:
            if boundary == "sealed":
                owner.register_completion(transfer, participant="stderr")
        with pytest.raises(RequestPolicyError) as refused:
            if boundary == "sealed":
                transfer.accept(threading.Thread())
            else:
                with open_session(
                    [sys.executable, "-c", "pass"],
                    {},
                    stream,
                    owner=owner,
                    stderr_transfer=transfer,
                ):
                    raise AssertionError("closed controller started a session")
        assert refused.value.reason == ("authorization" if boundary == "sealed" else "closed")
        assert not transfer.accepted and not stream.closed
    finally:
        stream.close()
    assert stream.closed


def test_transfer_without_a_controller_refuses_before_launch(tmp_path):
    marker = tmp_path / "child-started"
    with (tmp_path / "stderr.log").open("w") as stream:
        transfer = StderrTransfer(stream)
        try:
            with open_session(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path;Path(__import__('sys').argv[1]).touch()",
                    str(marker),
                ],
                {},
                stream,
                timeout=0.2,
                stderr_transfer=transfer,
            ):
                failure = (None, "opened")
        except Exception as error:  # noqa: BLE001 - compare the actual entry contract below.
            failure = (type(error), str(error))
        assert failure == (ValueError, "stderr transfer requires a controlled owner")
        assert not marker.exists()
        assert not transfer.accepted and not stream.closed


@dataclass(frozen=True, slots=True)
class TransferCase:
    owner: SupervisedRun
    transfer: StderrTransfer
    stream: TextIO
    writer: threading.Thread
    entered: threading.Event
    finished: threading.Event
    failures: list[BaseException]
    initiating: LookupError
    joins: list[tuple[float | None, bool]]


def test_duplicate_handoff_preserves_the_original_writer_custody(tmp_path):
    stream = (tmp_path / "stderr.log").open("w")
    transfer = StderrTransfer(stream)
    entered, release = threading.Event(), threading.Event()
    errors = []

    def write():
        entered.set()
        release.wait()
        with capture_outward_error(errors):
            stream.write("owned first writer\n")

    writer = threading.Thread(target=write, name="owned-original-stderr-writer")
    try:
        writer.start()
        assert entered.wait(1)
        transfer.accept(writer)
        with pytest.raises(RequestPolicyError) as refused:
            transfer.accept(threading.Thread(name="unaccepted-stderr-writer"))
        assert refused.value.reason == "authorization"
        with pytest.raises(RequestPolicyError) as unsettled:
            transfer.finish(CleanupDeadline(time.monotonic()))
        assert unsettled.value.reason == "accounting"
        assert writer.is_alive() and not stream.closed
        release.set()
        writer.join(2)
        assert not writer.is_alive() and errors == []
        transfer.finish(CleanupDeadline(time.monotonic() + 3))
        assert stream.closed
        assert (tmp_path / "stderr.log").read_bytes() == b"owned first writer\n"
    finally:
        release.set()
        if writer.ident is not None:
            writer.join(3)
        assert not writer.is_alive()
        closer = transfer._closer
        if closer is not None and closer.thread.ident is not None:
            closer.thread.join(3)
            assert not closer.thread.is_alive()
            closer.result.cancel()
        stream.close()


def expire_held_join(monkeypatch, thread, joins):
    def join(timeout=None):
        joins.append((timeout, thread.is_alive()))

    monkeypatch.setattr(thread, "join", join)


def expire_closer_join(monkeypatch, close, entered, joins):
    actual_start = _PortalCall.start

    def start(closer):
        actual_start(closer)
        if closer.operation is close:
            assert entered.wait(5), "The close did not reach its held operation"
            expire_held_join(monkeypatch, closer.thread, joins)

    monkeypatch.setattr(_PortalCall, "start", start)


def settle_transfer_threads(threads):
    for thread in threads:
        if thread.ident is not None:
            threading.Thread.join(thread, 5)
        assert not thread.is_alive()


@pytest.fixture
def transfer_case(tmp_path, monkeypatch, fault):
    release, entered, finished = threading.Event(), threading.Event(), threading.Event()
    stream = (tmp_path / "stderr.log").open("w")
    actual_close = stream.close
    transfer, owner = (
        StderrTransfer(stream),
        SupervisedRun.create(authorization(), tmp_path / "run"),
    )
    initiating = LookupError("owned initiating failure")
    writer = threading.Thread(target=release.wait if fault == "writer" else lambda: None)

    def close():
        if fault == "blocked-close":
            entered.set()
            release.wait()
        actual_close()
        if fault == "failed-close":
            raise OSError("owned file close failed")

    failures, joins = [], []

    def run():
        try:
            with capture_outward_error(failures), owner:
                owner.register_completion(transfer, participant="stderr")
                transfer.accept(writer)
                if fault == "failed-close":
                    raise initiating
        finally:
            finished.set()

    finisher = threading.Thread(target=run, name="owned-stderr-finisher")
    monkeypatch.setattr(stream, "close", close)
    if fault == "blocked-close":
        expire_closer_join(monkeypatch, close, entered, joins)
    try:
        writer.start()
        if fault == "writer":
            expire_held_join(monkeypatch, writer, joins)
        else:
            settle_transfer_threads((writer,))
        finisher.start()
        yield TransferCase(
            owner, transfer, stream, writer, entered, finished, failures, initiating, joins
        )
    finally:
        release.set()
        owner._stop.set()
        closer = transfer._closer
        if closer is not None and closer.thread.ident is not None:
            settle_transfer_threads((closer.thread,))
            # Only a joined producer can no longer publish its owned result.
            closer.result.cancel()
        settle_transfer_threads((finisher, writer, owner._observer))
        actual_close()


@pytest.mark.parametrize("fault", ["writer", "blocked-close", "failed-close"])
def test_uncertain_or_failed_close_retains_named_custody(transfer_case, fault):
    case = transfer_case
    # Guard deadlocked cleanup without imposing a half-second scheduler budget.
    assert case.finished.wait(10), "final file close blocked the outward cleanup"
    assert len(case.failures) == 1 and isinstance(case.failures[0], BaseExceptionGroup)
    assert case.transfer.accepted and not case.transfer.closed
    assert case.owner.pending_owners == ("controlled-stderr",)
    assert (
        case.owner.snapshot()["state"] == "failed"
        and not case.owner.snapshot()["observationComplete"]
    )
    assert case.stream.closed is (fault == "failed-close")
    if fault == "writer":
        assert case.transfer._closer is None
    if fault == "blocked-close":
        assert case.entered.wait(1)
    if fault == "failed-close":
        leaves = failure_leaves(case.failures[0])
        assert leaves[0] is case.initiating
        assert any(
            isinstance(error, RequestPolicyError) and error.reason == "accounting"
            for error in leaves
        )
    else:
        ((timeout, alive),) = case.joins
        assert alive and timeout is not None
        assert 0 < timeout <= CLEANUP_SECONDS


def test_live_writer_settles_before_transferred_file_custody_completes(tmp_path, monkeypatch):
    path, release = tmp_path / "stderr.log", threading.Event()
    with path.open("w") as stream:
        transfer = StderrTransfer(stream)
        owner = SupervisedRun.create(authorization(), tmp_path / "run")

        def write():
            release.wait()
            stream.write("last owned stderr\n")

        writer = threading.Thread(target=write, name="owned-final-stderr-writer")
        actual_join = writer.join

        def finish_writer(seconds=None):
            # Schedule the required actual join, not a general scheduler-independent wait.
            release.set()
            actual_join(seconds)

        monkeypatch.setattr(writer, "join", finish_writer)
        failure = None
        try:
            writer.start()
            try:
                with owner:
                    owner.register_completion(transfer, participant="stderr")
                    transfer.accept(writer)
            except Exception as error:  # noqa: BLE001 - assert the actual outward completion below.
                failure = error
            assert failure is None
            assert not writer.is_alive()
            assert transfer.closed and stream.closed
            assert path.read_text() == "last owned stderr\n"
            assert owner.pending_owners == ()
            summary = owner.snapshot()
            assert (summary["state"], summary["observationComplete"]) == ("completed", True)
        finally:
            release.set()
            if writer.ident is not None:
                actual_join(3)
            assert not writer.is_alive()


def test_accepted_child_startup_error_closes_the_transferred_file(tmp_path):
    stream = (tmp_path / "stderr.log").open("w")
    transfer = StderrTransfer(stream)
    owner = SupervisedRun.create(authorization(), tmp_path / "run")
    opened = False
    try:
        with (
            pytest.raises(BaseExceptionGroup),
            owner,
            open_session(
                [sys.executable, "-c", "raise SystemExit(7)"],
                {},
                stream,
                owner=owner,
                timeout=1,
                stderr_transfer=transfer,
            ),
        ):
            opened = True
        assert opened is False
        assert transfer.accepted and transfer.closed and stream.closed
        assert owner.pending_owners == () and owner.snapshot()["state"] == "failed"
    finally:
        stream.close()


@pytest.mark.parametrize("record", ["foreign", "other-stream", "spent"])
def test_invalid_transfer_refuses_before_new_resource_enrollment(tmp_path, record):
    stream = (tmp_path / "stderr.log").open("w")
    transfer = StderrTransfer(stream)
    offered = object() if record == "foreign" else transfer
    try:
        if record == "other-stream":
            offered = StderrTransfer(stream=io.StringIO())
        if record == "spent":
            writer = threading.Thread()
            writer.start()
            writer.join(2)
            assert not writer.is_alive()
            with SupervisedRun.create(authorization(), tmp_path / "prior") as prior:
                prior.register_completion(transfer, participant="stderr")
                transfer.accept(writer)
            assert transfer.closed and stream.closed
        with SupervisedRun.create(authorization(), tmp_path / "run") as owner:
            with (
                pytest.raises(RequestPolicyError) as refused,
                open_session(
                    [sys.executable, "-c", "pass"],
                    {},
                    stream,
                    owner=owner,
                    stderr_transfer=offered,
                ),
            ):
                raise AssertionError("invalid transfer acquired a session")
            assert refused.value.reason == "authorization"
            assert owner.pending_owners == ()
    finally:
        if not transfer.accepted:
            stream.close()
        if isinstance(offered, StderrTransfer) and not offered.accepted:
            offered.stream.close()
