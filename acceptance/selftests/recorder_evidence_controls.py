"""Offline fault controls for the recorder tests run as real failing JUnit cases."""

import json
import threading
from http.client import HTTPException
from pathlib import Path

import pytest

from nci_sip_acceptance import (
    record_selection,
    request_budget,
    request_supervision,
    request_transport,
)
from nci_sip_mcp.errors import PlatformError, RequestPolicyError
from nci_sip_mcp.evs import EVSError

UTF8 = "test_invalid_utf8_capture_is_refused_without_printing_its_bytes_or_publishing"
RELATION = "test_relation_samples_preserve_non_code_rows_without_sorting_or_replacing_them"
MODES = ("healthy", "distinct", "later", "unavailable")
STDERR_MODES = ("fixed_stderr", "release_stderr", "transport_stderr", "private_stderr")
UTF8_MODES = (*MODES, "private_stderr")
RELATION_MODES = (*MODES, *STDERR_MODES, "stale_during_read")
RELATION_SAMPLE_FETCH = 2  # First fetch is the selected concept; discovery uses the EVS client.
CREDENTIAL = "recorder-private-credential-7a4609"
QUERY = "recorder-private-query-f12c85"
BODY = "recorder-private-body-3f2a74"
EXCEPTION = "recorder-private-exception-ef101d"
TMP = "recorder-private-tmp-6f9bd0"
SENTINELS = (CREDENTIAL, QUERY, BODY, EXCEPTION, TMP)
PRIVATE_REPLY_HEADERS = f"Set-Cookie: token={CREDENTIAL}\r\nLocation: /sample?token={QUERY}\r\n"
PRIVATE_REPLY_FIXTURE_FAILURE = "private response fixture was not fully received"


def _private_inputs(monkeypatch, module):
    reply = module.reply
    temporary_directory = record_selection.TemporaryDirectory

    def private_reply(body, status=200, headers=""):
        # Replace the synthetic relation sample reply, not the authorized request.
        if body == ["code"]:
            return reply([BODY], status, headers + PRIVATE_REPLY_HEADERS)
        return reply(body, status, headers)

    def create_temporary(*args, prefix, **kwargs):
        return temporary_directory(*args, prefix=prefix + TMP + "-", **kwargs)

    monkeypatch.setattr(module, "reply", private_reply)
    monkeypatch.setattr(record_selection, "TemporaryDirectory", create_temporary)


def _caller_clock(monkeypatch):
    ident = threading.get_ident()
    now = [1000.0]
    monkeypatch.setattr(
        request_budget, "_clock", lambda: now[0] if threading.get_ident() == ident else 1000.0
    )
    return now


def _stale_before_contact(monkeypatch):
    now = _caller_clock(monkeypatch)
    fetch = record_selection._fetch

    def stale_fetch(*args):
        now[0] = 1000.0 + request_budget.STALE_SECONDS + 0.001
        return fetch(*args)

    monkeypatch.setattr(record_selection, "_fetch", stale_fetch)


def _stale_during_read(monkeypatch):
    now = _caller_clock(monkeypatch)
    read = request_transport._Request._read

    def stale_read(request, response, lease, success_limit):
        # Sample headers have arrived; let the actual AttemptLease.read guard refuse.
        if response.getheader("Location") == f"/sample?token={QUERY}":
            now[0] += request_budget.STALE_SECONDS + 0.001
        return read(request, response, lease, success_limit)

    monkeypatch.setattr(request_transport._Request, "_read", stale_read)


def _body_timeout_after_contact(monkeypatch):
    fetch, read = record_selection._fetch, request_transport._read_chunk
    selections = []

    def count_fetch(*args):
        selections.append(None)
        return fetch(*args)

    def read_or_timeout(response, maximum):
        if len(selections) == RELATION_SAMPLE_FETCH:
            _receive_private_reply(response)
            raise TimeoutError(EXCEPTION)
        return read(response, maximum)

    monkeypatch.setattr(record_selection, "_fetch", count_fetch)
    monkeypatch.setattr(request_transport, "_read_chunk", read_or_timeout)


def _receive_private_reply(response):
    # A fixture I/O error must not look like the modeled timeout after successful receipt.
    expected_body = json.dumps([BODY]).encode()
    try:
        received = (
            response.getheader("Set-Cookie"),
            response.getheader("Location"),
            response.read(len(expected_body)),
        )
    except OSError, ValueError, HTTPException:
        received = None
    if received != (f"token={CREDENTIAL}", f"/sample?token={QUERY}", expected_body):
        pytest.fail(PRIVATE_REPLY_FIXTURE_FAILURE, pytrace=False)


def _stderr_failure(monkeypatch, mode):
    failure = {
        "fixed_stderr": OSError(EXCEPTION),
        "release_stderr": PlatformError("release_not_available", EXCEPTION),
        "transport_stderr": EVSError(EXCEPTION),
        # A known first line is not enough to allow arbitrary trailing stderr.
        "private_stderr": ValueError(f"recording I/O or decoding failed.\n{EXCEPTION}"),
    }[mode]

    def fail_record(*_args):
        raise failure

    monkeypatch.setattr(record_selection, "_record", fail_record)


def _later_refusal(monkeypatch):
    note = request_supervision.SupervisedRun._note_failure_detail
    execute = record_selection.execute

    def later_note(owner, error):
        owner.run._mark_failed("closed", event=RequestPolicyError("closed"))
        note(owner, error)

    def later_execute(selected):
        try:
            return execute(selected)
        except RequestPolicyError:
            raise RequestPolicyError("closed") from None

    monkeypatch.setattr(request_supervision.SupervisedRun, "_note_failure_detail", later_note)
    monkeypatch.setattr(record_selection, "execute", later_execute)


def _unreadable_capture(monkeypatch):
    open_path = Path.open

    def open_or_fail(path, mode="r", *args, **kwargs):
        if path.name == "failed" and mode == "rb" and TMP in str(path):
            raise OSError(EXCEPTION)
        return open_path(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_or_fail)


def _activate_control(item, mode, monkeypatch):
    module = item.module
    _private_inputs(monkeypatch, module)
    if mode == "stale_during_read":
        _stale_during_read(monkeypatch)
        return
    if mode in STDERR_MODES:
        _stderr_failure(monkeypatch, mode)
        return
    fault = _stale_before_contact if item.originalname == UTF8 else _body_timeout_after_contact
    fault(monkeypatch)
    if mode == "later":
        observe = module.observe_recorder

        def observe_then_refuse(patch):
            report = observe(patch)
            _later_refusal(patch)
            return report

        monkeypatch.setattr(module, "observe_recorder", observe_then_refuse)
    elif mode == "unavailable":
        _unreadable_capture(monkeypatch)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    mode = item.callspec.params["recorder_control"]
    with pytest.MonkeyPatch.context() as monkeypatch:
        if mode != "healthy":
            _activate_control(item, mode, monkeypatch)
        return (yield)


def pytest_generate_tests(metafunc):
    if metafunc.function.__name__ in (UTF8, RELATION):
        metafunc.fixturenames.append("recorder_control")
        modes = UTF8_MODES if metafunc.function.__name__ == UTF8 else RELATION_MODES
        metafunc.parametrize("recorder_control", modes)
