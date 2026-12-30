"""Physical HTTP framing must not turn partial or ambiguous bytes into success."""

import sqlite3
import traceback
from contextlib import closing, nullcontext
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException, HTTPResponse
from pathlib import Path
from threading import Event, current_thread

import pytest
from http_receiver import PRODUCT_USER_AGENT, WireReceiver

from nci_sip_acceptance import request_budget
from nci_sip_acceptance.request_authorization import Authorization, Limits, RequestGrant
from nci_sip_acceptance.request_budget import AttemptLease
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_acceptance.request_transport import ControlledHttpPolicy, TransportCleanupError
from nci_sip_mcp import bounds
from nci_sip_mcp.bounds import CallDeadlineError, deadline_scope
from nci_sip_mcp.cadsr import CaDSRClient
from nci_sip_mcp.config import Settings
from nci_sip_mcp.errors import PlatformError, correlated
from nci_sip_mcp.http_client import (
    HttpClient,
    RequestPolicyError,
    UpstreamError,
    UpstreamRejectedError,
    UpstreamTimeoutError,
    UpstreamUnavailableError,
)
from nci_sip_mcp.invocation import call
from nci_sip_mcp.request_policy import using_request_policy

# The independently scripted JSON document below has twelve wire bytes.
JSON_BYTES = 12
# The core's reviewed error-prefix contract is independent of the client success limit.
ERROR_PREFIX_BYTES = 4096
UNREPRESENTABLE_LENGTH = b"Content-Length: " + b"9" * 5000 + b"\r\n"
DUPLICATE_TRANSFER = b"Transfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n"


@pytest.fixture(autouse=True)
def pin_ledger_clock(monkeypatch):
    # Observerless transport tests must not age out while retaining real SQLite waits
    # and core call deadlines. Supervision timing belongs to its own self-tests.
    monkeypatch.setattr(request_budget, "_clock", lambda: 1_000.0)


def owned_client(receiver, owner, *, limit=64, attempts=1):
    return HttpClient(
        receiver.origin,
        label="owned",
        timeout_seconds=1,
        max_attempts=attempts,
        retry_backoff_seconds=0,
        max_response_bytes=limit,
        size_bound="owned",
        request_policy=ControlledHttpPolicy(owner.run),
        user_agent=PRODUCT_USER_AGENT,
    )


class TransportTestRun(SupervisedRun):
    def _start_observer(self) -> None:
        """Keep supervision's summaries and cleanup without an unrelated ledger writer."""


def owned_run(
    tmp_path,
    receiver,
    *,
    response_bytes=64,
    total_bytes=8194,
    seconds=300,
    run_type: type[SupervisedRun] = TransportTestRun,
):
    grant = RequestGrant(
        "GET",
        receiver.origin + "/owned",
        (("accept", "application/json"), ("user-agent", PRODUCT_USER_AGENT)),
    )
    return run_type.create(
        Authorization(
            (grant,),
            Limits(response_bytes=response_bytes, total_bytes=total_bytes, seconds=seconds),
            "a" * 64,
        ),
        tmp_path,
    )


def stall_observer_at_refusal(owner, monkeypatch):
    refusing, held, release, finished = Event(), Event(), Event(), Event()
    pulse, guard, refuse = owner._pulse, owner.run._guard, owner.run.refuse

    def pulse_after_entry():
        # Idle pulses must not contend with request admission or block teardown.
        if not refusing.is_set() or release.is_set():
            return
        try:
            pulse()
        finally:
            finished.set()

    def hold_heartbeat(connection, delay=0):
        if current_thread() is owner._observer:
            # The heartbeat already owns BEGIN IMMEDIATE here.
            held.set()
            assert release.wait(10), "The framing refusal did not release the writer"
        return guard(connection, delay)

    def refuse_during_heartbeat(reason):
        assert reason == "transport"
        refusing.set()
        try:
            assert held.wait(10), "The heartbeat did not acquire its write transaction"
            return refuse(reason)
        finally:
            # Release before transport cleanup needs another ledger transaction.
            release.set()
            if held.is_set():
                assert finished.wait(10), "The heartbeat did not leave its write transaction"

    monkeypatch.setattr(owner, "_pulse", pulse_after_entry)
    monkeypatch.setattr(owner.run, "_guard", hold_heartbeat)
    monkeypatch.setattr(owner.run, "refuse", refuse_during_heartbeat)


@pytest.mark.parametrize(
    "fields,body,known",
    [
        (b"Content-Length: 20\r\n", b'{"ok": true}', 12),
        (b"Content-Length: 12\r\nContent-Length: 13\r\n", b'{"ok": true}', 0),
        (
            b"Transfer-Encoding: chunked\r\nContent-Length: 12\r\n",
            b'c\r\n{"ok": true}\r\n0\r\n\r\n',
            0,
        ),
        (b"Content-Encoding: gzip\r\nContent-Length: 12\r\n", b'{"ok": true}', 0),
        (b"Transfer-Encoding: gzip\r\n", b'{"ok": true}', 0),
        (DUPLICATE_TRANSFER, b'c\r\n{"ok": true}\r\n0\r\n\r\n', 0),
        (UNREPRESENTABLE_LENGTH, b'{"ok": true}', 0),
    ],
    ids=[
        "truncated-valid-json",
        "conflicting-length",
        "conflicting-framing",
        "unsupported-encoding",
        "unsupported-transfer",
        "duplicate-transfer",
        "unrepresentable-declared-length",
    ],
)
@pytest.mark.usefixtures("integer_conversion_limit")
def test_invalid_framing_cannot_return_success(tmp_path, fields, body, known):
    unrepresentable = fields == UNREPRESENTABLE_LENGTH
    reply = b"HTTP/1.1 200 OK\r\n" + fields + b"\r\n" + body
    # Keep good JSON available on a second contact so a retry cannot masquerade as refusal.
    recovery = b'HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{"ok": true}'
    with WireReceiver([reply, recovery]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with pytest.raises(UpstreamError) as caught, owner:
            owned_client(receiver, owner, attempts=3 if unrepresentable else 1).get_json("/owned")
        if unrepresentable or fields.startswith(b"Transfer-Encoding:"):
            assert type(caught.value) is RequestPolicyError
            assert caught.value.reason == "transport", (
                f"contacts={receiver.contacts}; notes={getattr(caught.value, '__notes__', ())!r}"
            )
            assert caught.value.details == {}
        snapshot = owner.run.snapshot()
        if unrepresentable:
            assert (snapshot.failure, snapshot.attempts) == ("transport", 1)
        assert receiver.contacts == 1
        assert snapshot.transport_entries == 1
        assert snapshot.consumed_body_bytes == known
        assert snapshot.pending_receipts == 0
        assert snapshot.active == 0
        assert snapshot.observation_complete is True
        assert owner.snapshot()["state"] == "failed"


def test_framing_refusal_reports_accounting_when_heartbeat_holds_writer(tmp_path, monkeypatch):
    reply = b"HTTP/1.1 200 OK\r\n" + DUPLICATE_TRANSFER + b'\r\nc\r\n{"ok": true}\r\n0\r\n\r\n'
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver, run_type=SupervisedRun)
        with monkeypatch.context() as patch:
            stall_observer_at_refusal(owner, patch)
            with pytest.raises(RequestPolicyError) as caught, owner:
                owned_client(receiver, owner, attempts=3).get_json("/owned")
        assert type(caught.value) is RequestPolicyError
        assert caught.value.reason == "accounting"
        records = owner.run.immediate_refusals()
        assert records["dropped"] == 0
        assert [(record["stage"], record["caught"]) for record in records["records"]] == [
            (
                "begin",
                {
                    "category": "sqlite",
                    "sqlite_errorcode": sqlite3.SQLITE_BUSY,
                    "sqlite_errorname": "SQLITE_BUSY",
                },
            )
        ]
        with pytest.raises(RequestPolicyError) as later:
            owner.run.refuse("transport")
        assert later.value.reason == "accounting"
        with pytest.raises(RequestPolicyError) as denied:
            owned_client(receiver, owner).get_json("/owned")
        assert denied.value.reason == "closed"
        snapshot = owner.run.snapshot()
        assert (snapshot.failure, snapshot.active, snapshot.pending_receipts) == (
            "accounting",
            0,
            0,
        )
        assert (receiver.contacts, snapshot.transport_entries) == (1, 1)


@pytest.mark.parametrize(
    "fields,body",
    [
        (b"", b'{"ok": true}'),
        (b"Content-Length: 12\r\n", b'{"ok": true}FORBIDDEN-TRAILER'),
        (b"Transfer-Encoding: chunked\r\n", b'c\r\n{"ok": true}\r\n0\r\n\r\n'),
    ],
    ids=["bounded-eof", "declared-shorter", "chunked"],
)
def test_valid_framing_returns_only_framed_bytes(tmp_path, fields, body):
    with WireReceiver([b"HTTP/1.1 200 OK\r\n" + fields + b"\r\n" + body]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with owner:
            assert owned_client(receiver, owner).get_json("/owned") == {"ok": True}
        snapshot = owner.run.snapshot()
        assert snapshot.consumed_body_bytes == JSON_BYTES
        assert snapshot.active == snapshot.pending_receipts == 0


def test_unknown_chunk_progress_closes_admission_without_retry(tmp_path):
    reply = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nNOT-A-CHUNK\r\n"
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with pytest.raises(RequestPolicyError) as caught, owner:
            owned_client(receiver, owner, attempts=3).get_json("/owned")
        assert caught.value.reason == "transport"
        assert str(caught.value) == "Controlled upstream request refused."
        assert caught.value.details == {}
        snapshot = owner.run.snapshot()
        assert (receiver.contacts, snapshot.transport_entries) == (1, 1)
        assert snapshot.attempts == 1
        assert (snapshot.active, snapshot.pending_receipts) == (1, 1)
        assert snapshot.consumed_body_bytes == 0
        assert snapshot.observation_complete is False


@pytest.mark.parametrize("length,body", [(0, b""), (4, b"nope"), (4, b"")])
def test_error_read_completeness_preserves_status_classification(tmp_path, length, body):
    reply = f"HTTP/1.1 404 Private status\r\nContent-Length: {length}\r\n\r\n".encode() + body
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with owner, pytest.raises(UpstreamError) as caught:
            owned_client(receiver, owner).get_json("/owned")
        assert isinstance(caught.value, UpstreamRejectedError)
        assert caught.value.details["status"] == HTTPStatus.NOT_FOUND
        assert (receiver.contacts, owner.run.snapshot().consumed_body_bytes) == (1, len(body))


def test_cleanup_retains_sanitized_initiating_and_close_failures(tmp_path, monkeypatch):
    original = HTTPResponse.close
    failed = set()

    def close_then_fail(response):
        original(response)
        if id(response) not in failed:
            failed.add(id(response))
            raise OSError("PRIVATE-CLOSE-DETAIL")

    monkeypatch.setattr(HTTPResponse, "close", close_then_fail)
    reply = b'HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n{"ok": true}'
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with pytest.raises(UpstreamError) as caught, owner:
            owned_client(receiver, owner).get_json("/owned")
        error = caught.value
        assert isinstance(error, RequestPolicyError)
        assert type(error).__name__ == "TransportCleanupError"
        assert isinstance(error.initiating, HTTPException)
        assert str(error.initiating) == "Controlled upstream response framing failed."
        assert tuple(map(str, error.cleanup_errors)) == (
            "Controlled upstream transport cleanup failed.",
        )
        assert error.details == {}
        assert "PRIVATE" not in repr(error)
        assert owner.run.snapshot().consumed_body_bytes == JSON_BYTES


@pytest.mark.parametrize("kind", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("publication_failure", [False, True])
@pytest.mark.parametrize("prior_reason", [None, "response_limit"])
def test_unexpected_cleanup_closes_admission_when_group_is_caught(
    tmp_path, monkeypatch, kind, publication_failure, prior_reason
):
    fault = kind("PRIVATE-CLEANUP-BUG")
    original_close, original_open = HTTPResponse.close, Path.open

    def fail_close(response):
        original_close(response)
        if prior_reason:
            with pytest.raises(RequestPolicyError):
                owner.run.refuse(prior_reason)
        raise fault

    def fail_publication(path, mode="r", *args, **kwargs):
        if publication_failure and path.name == "failed" and mode == "x":
            raise OSError("PRIVATE-PUBLICATION-FAILURE")
        return original_open(path, mode, *args, **kwargs)

    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver)
        outer = None
        try:
            with owner:
                with monkeypatch.context() as patch:
                    patch.setattr(HTTPResponse, "close", fail_close)
                    patch.setattr(Path, "open", fail_publication)
                    with pytest.raises(BaseExceptionGroup) as caught:
                        owned_client(receiver, owner).get_json("/owned")
                errors = caught.value.exceptions
                assert errors[0] is fault
                reasons = [
                    error.reason for error in errors if isinstance(error, RequestPolicyError)
                ]
                assert reasons == (["accounting"] if publication_failure else [])
                with pytest.raises(RequestPolicyError) as denied:
                    owner.run.check_wait(0)
                assert denied.value.reason == "closed"
        except RequestPolicyError as error:
            outer = error
        assert isinstance(outer, RequestPolicyError)
        snapshot = owner.run.snapshot()
        assert snapshot.failure == (prior_reason or "transport")
        assert owner.snapshot()["state"] == "failed"
        assert (snapshot.active, snapshot.pending_receipts, receiver.contacts) == (0, 0, 1)


def test_deadline_checks_after_known_fragment_before_waiting_for_more(tmp_path, monkeypatch):
    clock, finished = [0.0], Event()
    monkeypatch.setattr(bounds, "monotonic", lambda: clock[0])

    read1 = HTTPResponse.read1

    def expire_after_fragment(response, maximum):
        fragment = read1(response, maximum)
        clock[0] = 2.0
        return fragment

    monkeypatch.setattr(HTTPResponse, "read1", expire_after_fragment)

    def partial(handler):
        handler.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{"ok": ')
        handler.wfile.flush()
        assert finished.wait(2), "The client did not stop its owned partial response"

    with WireReceiver([partial]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with pytest.raises((UpstreamError, CallDeadlineError)) as caught, owner, deadline_scope(1):
            try:
                owned_client(receiver, owner).get_json("/owned")
            finally:
                finished.set()
        assert isinstance(caught.value, CallDeadlineError)
        snapshot = owner.run.snapshot()
        assert (snapshot.consumed_body_bytes, snapshot.active, snapshot.pending_receipts) == (
            7,
            0,
            0,
        )
        assert receiver.contacts == 1
        assert snapshot.observation_complete is True


@pytest.mark.parametrize(
    "client_limit,policy_limit,refused,known",
    [(12, 64, False, 12), (11, 64, True, 12), (64, 11, True, 12), (1, 64, True, 2)],
)
def test_success_sentinel_records_exact_authorized_bytes(
    tmp_path, client_limit, policy_limit, refused, known
):
    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver, response_bytes=policy_limit)
        outcome = None
        try:
            with owner:
                outcome = owned_client(receiver, owner, limit=client_limit).get_json("/owned")
        except RequestPolicyError as error:
            outcome = error.reason
        assert outcome == ("response_limit" if refused else {"ok": True})
        snapshot = owner.run.snapshot()
        assert snapshot.consumed_body_bytes == known
        assert snapshot.active == snapshot.pending_receipts == 0
        assert receiver.contacts == 1


@pytest.mark.parametrize(
    "status,body,message",
    [
        (400, b"x" * 4097, ""),
        (404, b'{"message":"bounded message"}' + b" " * (4097 - 29), "bounded message"),
    ],
    ids=["invalid-json", "bounded-json-prefix"],
)
def test_error_prefix_reserves_more_than_small_success_limit(
    tmp_path, caplog, status, body, message
):
    reply = f"HTTP/1.1 {status} Private status\r\nContent-Length: 4097\r\n\r\n".encode() + body
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver, response_bytes=8192, total_bytes=16386)
        with owner, pytest.raises(UpstreamRejectedError) as caught:
            owned_client(receiver, owner, limit=12).get_json("/owned")
        assert caught.value.body_message == message
        assert caught.value.details == {"surface": "owned", "status": status, "attempts": 1}
        assert "Private status" not in str(caught.value) + caplog.text
        snapshot = owner.run.snapshot()
        assert snapshot.consumed_body_bytes == ERROR_PREFIX_BYTES
        assert snapshot.active == snapshot.pending_receipts == 0
        assert receiver.contacts == snapshot.transport_entries == 1


def test_aggregate_shortage_refuses_before_another_contact(tmp_path):
    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver, total_bytes=65)
        with pytest.raises(RequestPolicyError) as caught, owner:
            client = owned_client(receiver, owner)
            assert client.get_json("/owned") == {"ok": True}
            client.get_json("/owned")
        assert caught.value.reason == "byte_limit"
        snapshot = owner.run.snapshot()
        assert (receiver.contacts, snapshot.attempts, snapshot.transport_entries) == (1, 1, 1)
        assert snapshot.consumed_body_bytes == JSON_BYTES


@pytest.mark.parametrize(
    "first,expected_waits",
    [
        (b'HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n{"ok": true}', []),
        (
            (
                b"HTTP/1.1 429 Slow down\r\nRetry-After: 0\r\n"
                b"Retry-After: 99\r\nContent-Length: 0\r\n\r\n"
            ),
            [2],
        ),
        (
            (
                b"HTTP/1.1 429 Slow down\r\nRetry-After: 2\r\n"
                b"Retry-After: 99\r\nContent-Length: 0\r\n\r\n"
            ),
            [2],
        ),
        (b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n", [2]),
        (
            (
                b"HTTP/1.1 429 Slow down\r\nRetry-After: Wed, 21 Oct 2015 07:28:00\r\n"
                b"Content-Length: 0\r\n\r\n"
            ),
            [2],
        ),
    ],
    ids=[
        "known-truncation",
        "first-retry-after",
        "positive-first-retry-after",
        "server-error",
        "zone-less-email-date",
    ],
)
def test_known_retryable_response_spends_a_separate_lease(
    tmp_path, first, expected_waits, monkeypatch
):
    with WireReceiver([first]) as receiver:
        owner = owned_run(tmp_path, receiver)
        waits = []
        monkeypatch.setattr(bounds, "monotonic", lambda: sum(waits))
        with owner:
            client = owned_client(receiver, owner, attempts=3)
            client.sleep = waits.append
            assert client.get_json("/owned") == {"ok": True}
        snapshot = owner.run.snapshot()
        assert (
            receiver.contacts,
            snapshot.logical,
            snapshot.attempts,
            snapshot.transport_entries,
        ) == (2, 1, 2, 2)
        assert snapshot.active == snapshot.pending_receipts == 0
        assert waits == expected_waits
        assert snapshot.consumed_body_bytes == (24 if first.startswith(b"HTTP/1.1 200") else 12)


def test_api_pause_reduces_the_controlled_wire_timeout_before_connect(tmp_path, monkeypatch):
    """The provider prepares its connection before the core can impose the pause."""
    timeouts, waits = [], []
    connect = HTTPConnection.connect

    def observed(connection):
        timeouts.append(connection.timeout)
        connect(connection)

    monkeypatch.setattr(HTTPConnection, "connect", observed)
    monkeypatch.setattr(bounds, "monotonic", lambda: sum(waits))
    busy = b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n"
    with WireReceiver([busy]) as receiver, owned_run(tmp_path, receiver) as owner:
        client = owned_client(receiver, owner, attempts=2)
        client.timeout_seconds = 10
        client.sleep = waits.append
        with deadline_scope(8):
            assert client.get_json("/owned") == {"ok": True}
        assert timeouts == [8, 6]


@pytest.mark.parametrize(
    "status,body_times_out",
    [(429, False), (503, False), (503, True)],
    ids=["429-before-body", "503-before-body", "503-after-body-timeout"],
)
def test_controlled_overload_headers_pause_other_calls_without_a_body(
    tmp_path, monkeypatch, status, body_times_out
):
    monkeypatch.setattr(bounds, "monotonic", lambda: 1_000.0)
    busy = f"HTTP/1.1 {status} Busy\r\nRetry-After: 7\r\nContent-Length: 2\r\n\r\n{{}}".encode()
    with WireReceiver([busy]) as receiver:
        owner = owned_run(tmp_path, receiver)
        client = owned_client(receiver, owner)
        # Another client of the same API shares the pause, not the controlled run's ledger.
        peer = HttpClient(
            receiver.origin,
            label="owned",
            timeout_seconds=1,
            max_attempts=1,
            retry_backoff_seconds=0,
            max_response_bytes=64,
            size_bound="owned",
            user_agent=PRODUCT_USER_AGENT,
            starts=client.starts,
        )

        def probe():
            with deadline_scope(1):
                return call("lookup", lambda: peer.get_json("/peer"))

        replies = []
        read = HTTPResponse.read1

        def read_body(response, amount):
            if response.status == status and not replies:
                if body_times_out:
                    raise TimeoutError("simulated socket timeout on the first body read")
                replies.append(probe())  # Headers are parsed, but no body read has begun.
            return read(response, amount)

        monkeypatch.setattr(HTTPResponse, "read1", read_body)
        expected_failure = RequestPolicyError if body_times_out else UpstreamUnavailableError
        # A failed read also closes the ledger. The supervisor must report it on exit.
        terminal = pytest.raises(RequestPolicyError) if body_times_out else nullcontext()
        with terminal, owner, pytest.raises(expected_failure):
            client.get_json("/owned")
        if body_times_out:
            assert owner.run.snapshot().failure == "transport"
            replies.append(probe())

        assert [reply.get("error", {}).get("details") for reply in replies] == [
            {"surface": "owned", "retryAfter": "7"}
        ], replies
        assert replies[0]["error"]["code"] == "upstream_unavailable"
        assert receiver.contacts == 1


@pytest.mark.parametrize("body", [b"not-json", b'"\xff"', b'{"apiResponse":{"type":"E"}}'])
def test_provider_preserves_existing_terminal_parser(tmp_path, body):
    reply = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with owner, pytest.raises(PlatformError) as caught:
            client = owned_client(receiver, owner, attempts=3)
            client.get_json("/owned")
        assert caught.value.code == "upstream_unavailable"
        assert caught.value.details == {"surface": "owned", "attempts": 1}
        assert (receiver.contacts, owner.run.snapshot().consumed_body_bytes) == (1, len(body))


def test_form_absence_is_interpreted_by_existing_consumer(tmp_path):
    body = b'{"form":null,"apiResponse":{"type":"E"}}'
    reply = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
    path = "/NCIFormAPI.v2_0:NciFormApiRad/Form/5406471"
    with WireReceiver([reply]) as receiver:
        grant = RequestGrant(
            "GET",
            receiver.origin + path,
            (("accept", "application/json"), ("user-agent", PRODUCT_USER_AGENT)),
        )
        owner = SupervisedRun.create(Authorization((grant,), Limits(), "a" * 64), tmp_path)
        with owner, using_request_policy(ControlledHttpPolicy(owner.run)):
            client = CaDSRClient(
                Settings(cadsr_base_url=receiver.origin), user_agent=PRODUCT_USER_AGENT
            )
            with pytest.raises(PlatformError) as caught:
                client.get_form("5406471")
        assert caught.value.code == "not_found"
        assert caught.value.details == {"identifiers": ["5406471"]}
        assert [request[1] for request in receiver.requests] == [path]
        assert owner.run.snapshot().consumed_body_bytes == len(body)


@pytest.mark.parametrize(
    "stage,limit,reason,initiating,active,prior_reason",
    [
        ("close", 64, "transport", None, 0, None),
        ("close", 11, "response_limit", "RequestPolicyError", 0, None),
        ("release", 64, "accounting", None, 1, None),
        ("close", 64, "byte_limit", None, 0, "byte_limit"),
    ],
)
def test_expected_cleanup_preserves_policy_reason_and_retirement(
    tmp_path, monkeypatch, stage, limit, reason, initiating, active, prior_reason
):
    original = HTTPConnection.close

    def fail_close(connection):
        original(connection)
        if prior_reason:
            with pytest.raises(RequestPolicyError):
                owner.run.refuse(prior_reason)
        raise OSError("PRIVATE-CONNECTION-CLOSE")

    def fail_release(_lease):
        raise RequestPolicyError("accounting")

    if stage == "close":
        monkeypatch.setattr(HTTPConnection, "close", fail_close)
    else:
        monkeypatch.setattr(AttemptLease, "release", fail_release)
    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver)
        with (
            pytest.raises((RequestPolicyError, BaseExceptionGroup)),
            owner,
            pytest.raises(RequestPolicyError) as caught,
        ):
            owned_client(receiver, owner, limit=limit, attempts=3).get_json("/owned")
        error = caught.value
        assert type(error).__name__ == "TransportCleanupError"
        assert error.reason == reason
        assert error.details == {}
        assert (type(error.initiating).__name__ if error.initiating else None) == initiating
        assert [type(item).__name__ for item in error.cleanup_errors] == [
            "OSError" if stage == "close" else "RequestPolicyError"
        ]
        snapshot = owner.run.snapshot()
        assert (snapshot.consumed_body_bytes, snapshot.active, receiver.contacts) == (12, active, 1)
        assert snapshot.failure == reason
        assert snapshot.observation_complete is (not active)
        assert owner.snapshot()["state"] == "failed"
        if stage == "release":
            detail = owner.run.failure_detail()
            assert detail is not None and detail["category"] == "other"
            assert (detail["origin"]["module"], detail["origin"]["function"]) == (
                "request_budget",
                "_mark_failed",
            )


@pytest.mark.parametrize("limit", [False, 0, -1, 1.5])
def test_malformed_client_limit_refuses_before_reservation_or_io(tmp_path, limit):
    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver)
        with pytest.raises(RequestPolicyError) as caught, owner:
            owned_client(receiver, owner, limit=limit).get_json("/owned")
        assert caught.value.reason == "authorization"
        snapshot = owner.run.snapshot()
        assert (snapshot.attempts, snapshot.transport_entries, receiver.contacts) == (0, 0, 0)


def entry_receipt_fault(owner, monkeypatch, after_commit):
    if not after_commit:
        with (
            closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as connection,
            connection,
        ):
            connection.execute(
                "CREATE TRIGGER reject_receipt BEFORE UPDATE OF entered ON leases "
                "WHEN NEW.entered=1 BEGIN SELECT RAISE(FAIL,'synthetic receipt failure'); END"
            )
        return
    original, armed = sqlite3.connect, [True]

    class ReceiptConnection(sqlite3.Connection):
        receipted = False

        def execute(self, sql, *args, **kwargs):
            result = super().execute(sql, *args, **kwargs)
            if sql == "UPDATE run SET entered=entered+1":
                self.receipted = True
            return result

        def close(self):
            super().close()
            if armed[0] and self.receipted:
                armed[0] = False
                raise OSError("PRIVATE-RECEIPT-CLOSE")

    def connect(database, *args, **kwargs):
        ledger = owner.run.directory / "ledger.sqlite"
        if str(database).partition("?")[0] in (str(ledger), ledger.as_uri()):
            kwargs["factory"] = ReceiptConnection
        return original(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)


@pytest.mark.parametrize("after_commit,entries,active,pending", [(False, 0, 1, 1), (True, 1, 0, 0)])
def test_expected_transport_and_entry_receipt_failures_have_fixed_public_record(
    tmp_path, monkeypatch, after_commit, entries, active, pending
):
    with WireReceiver([b"PRIVATE-INVALID-STATUS\r\n\r\n"]) as receiver:
        grant = RequestGrant(
            "GET",
            receiver.origin + "/owned",
            (
                ("accept", "application/json"),
                ("user-agent", PRODUCT_USER_AGENT),
                ("x-correlation-id", "policy-test"),
            ),
        )
        owner = SupervisedRun.create(
            Authorization((grant,), Limits(response_bytes=64), "a" * 64), tmp_path
        )
        entry_receipt_fault(owner, monkeypatch, after_commit)
        result = None
        with (
            pytest.raises((RequestPolicyError, BaseExceptionGroup, HTTPException)) as outer,
            correlated("policy-test"),
            owner,
        ):
            client = owned_client(receiver, owner, attempts=3)
            result = call("controlled-http", lambda: client.get_json("/owned"))
        snapshot = owner.run.snapshot()
        assert (receiver.contacts, snapshot.transport_entries) == (1, entries)
        assert (snapshot.active, snapshot.pending_receipts, snapshot.consumed_body_bytes) == (
            active,
            pending,
            0,
        )
        assert snapshot.observation_complete is (not pending)
        assert owner.snapshot()["state"] == "failed"
        assert result == {
            "error": {
                "code": "upstream_unavailable",
                "message": "Controlled upstream request refused. Do not repeat the call; "
                "contact the service operator to review the request.",
                "correlationId": "policy-test",
            }
        }
        assert "PRIVATE" not in "".join(traceback.format_exception(outer.value))


@pytest.mark.parametrize("kind", [RuntimeError, KeyboardInterrupt])
def test_unexpected_entry_failure_is_not_normalized_with_receipt_failure(
    tmp_path, monkeypatch, kind
):
    fault = kind("PRIVATE-ENTRY-BUG")
    original = HTTPConnection.getresponse

    def response_then_fail(connection):
        original(connection).close()
        raise fault

    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver)
        entry_receipt_fault(owner, monkeypatch, False)
        monkeypatch.setattr(HTTPConnection, "getresponse", response_then_fail)
        with pytest.raises(BaseExceptionGroup) as caught, owner:
            owned_client(receiver, owner).get_json("/owned")
        assert caught.value.exceptions[0] is fault
        assert isinstance(caught.value.exceptions[1], RequestPolicyError)
        snapshot = owner.run.snapshot()
        assert (snapshot.active, snapshot.pending_receipts, receiver.contacts) == (1, 1, 1)


@pytest.mark.parametrize(
    "kind,public_kind,fixed_text,details",
    [
        (
            TimeoutError,
            UpstreamTimeoutError,
            "Controlled upstream transport timed out.",
            {"surface": "owned", "seconds": 1, "attempts": 1},
        ),
        (
            OSError,
            UpstreamUnavailableError,
            "Controlled upstream transport failed.",
            {"surface": "owned", "attempts": 1},
        ),
    ],
    ids=["timeout", "oserror"],
)
@pytest.mark.parametrize("cleanup", [False, True])
def test_owned_transport_error_preserves_caller_and_cleanup_contracts(
    tmp_path, monkeypatch, caplog, cleanup, kind, public_kind, fixed_text, details
):
    original_response, original_close = HTTPConnection.getresponse, HTTPConnection.close

    def response_then_fail(connection):
        original_response(connection).close()
        raise kind("PRIVATE-TRANSPORT-DETAIL")

    def close_then_fail(connection):
        original_close(connection)
        raise OSError("PRIVATE-CLOSE-DETAIL")

    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver)
        monkeypatch.setattr(HTTPConnection, "getresponse", response_then_fail)
        if cleanup:
            monkeypatch.setattr(HTTPConnection, "close", close_then_fail)
        client = owned_client(receiver, owner)
        with pytest.raises(Exception) as caught, owner:
            client.get_json("/owned")
        error = caught.value
        if cleanup:
            assert type(error) is TransportCleanupError
            assert error.reason == "transport"
            assert type(error.initiating) is kind
            assert str(error.initiating) == fixed_text
            assert tuple(type(item) for item in error.cleanup_errors) == (OSError,)
            assert tuple(map(str, error.cleanup_errors)) == (
                "Controlled upstream transport cleanup failed.",
            )
            assert error.details == {}
        else:
            assert type(error) is public_kind
            assert str(error) == "owned request failed for /owned: transport failure"
            assert error.details == details
        assert "PRIVATE" not in repr(error) + str(error.details) + caplog.text
        assert "PRIVATE" not in "".join(traceback.format_exception(error))
        snapshot = owner.run.snapshot()
        assert (receiver.contacts, snapshot.transport_entries) == (1, 1)
        assert (snapshot.active, snapshot.pending_receipts, snapshot.consumed_body_bytes) == (
            0,
            0,
            0,
        )
        assert snapshot.observation_complete is True
        assert owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize("kind", [OSError, RuntimeError])
def test_cleanup_observation_failure_remains_visible_and_closes_admission(
    tmp_path, monkeypatch, kind
):
    original_close, original_read = HTTPConnection.close, Path.read_text
    request_thread = current_thread()
    observation = kind("PRIVATE-OBSERVATION-DETAIL")
    close_error = RequestPolicyError("response_limit")

    def close_then_fail(connection):
        original_close(connection)
        raise close_error

    def fail_owned_observation(path, *args, **kwargs):
        if path == marker and current_thread() is request_thread and path.exists():
            raise observation
        return original_read(path, *args, **kwargs)

    with WireReceiver() as receiver:
        owner = owned_run(tmp_path, receiver)
        marker = owner.run.directory / "failed"
        with pytest.raises(RequestPolicyError) as terminal, owner:
            with monkeypatch.context() as patch:
                patch.setattr(HTTPConnection, "close", close_then_fail)
                patch.setattr(Path, "read_text", fail_owned_observation)
                with pytest.raises((RequestPolicyError, BaseExceptionGroup)) as caught:
                    owned_client(receiver, owner).get_json("/owned")
            error = caught.value
            if kind is OSError:
                assert type(error) is TransportCleanupError
                assert error.reason == "response_limit"
                assert error.initiating is None
                assert tuple(type(item) for item in error.cleanup_errors) == (
                    RequestPolicyError,
                    OSError,
                )
                assert error.cleanup_errors[0].reason == "response_limit"
                assert tuple(map(str, error.cleanup_errors)) == (
                    "Controlled upstream request refused.",
                    "Controlled upstream transport cleanup failed.",
                )
                assert error.details == {}
                assert "PRIVATE" not in "".join(traceback.format_exception(error))
            else:
                assert type(error) is ExceptionGroup
                assert error.exceptions == (close_error, observation)
                assert error.exceptions[1] is observation
            with pytest.raises(RequestPolicyError) as denied:
                owner.run.check_wait(0)
            assert denied.value.reason == "closed"
        assert terminal.value.reason == "response_limit"
        snapshot = owner.run.snapshot()
        assert snapshot.failure == "response_limit"
        assert (receiver.contacts, snapshot.transport_entries, snapshot.consumed_body_bytes) == (
            1,
            1,
            12,
        )
        assert (snapshot.active, snapshot.pending_receipts, snapshot.observation_complete) == (
            0,
            0,
            True,
        )
        assert owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize("status", [204, 304])
def test_bodyless_status_rejects_mixed_physical_framing(tmp_path, status):
    reply = (
        f"HTTP/1.1 {status} Owned status\r\n".encode()
        + b"Content-Length: 0\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
    )
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver)
        with pytest.raises((UpstreamError, PlatformError)) as caught, owner:
            owned_client(receiver, owner, attempts=3).get_json("/owned")
        assert type(caught.value) is RequestPolicyError
        assert caught.value.reason == "transport"
        assert str(caught.value) == "Controlled upstream request refused."
        assert caught.value.details == {}
        snapshot = owner.run.snapshot()
        assert (receiver.contacts, snapshot.transport_entries, snapshot.attempts) == (1, 1, 1)
        assert (snapshot.consumed_body_bytes, snapshot.active, snapshot.pending_receipts) == (
            0,
            0,
            0,
        )
        assert snapshot.failure == "transport"
        assert snapshot.observation_complete is True
        assert owner.snapshot()["state"] == "failed"


def test_retry_delay_refused_before_sleep_or_second_contact(tmp_path):
    # A long overload pause would stop the retry before it reaches the run deadline gate.
    reply = b"HTTP/1.1 500 Error\r\nRetry-After: 60\r\nContent-Length: 0\r\n\r\n"
    with WireReceiver([reply]) as receiver:
        owner = owned_run(tmp_path, receiver, seconds=30)
        waits, outcome = [], None
        try:
            with owner:
                client = owned_client(receiver, owner, attempts=3)
                client.sleep = waits.append
                outcome = client.get_json("/owned")
        except RequestPolicyError as error:
            outcome = error.reason
        assert outcome == "deadline"
        assert waits == []
        snapshot = owner.run.snapshot()
        assert (
            receiver.contacts,
            snapshot.logical,
            snapshot.attempts,
            snapshot.transport_entries,
            snapshot.consumed_body_bytes,
        ) == (1, 1, 1, 1, 0)
        assert snapshot.active == snapshot.pending_receipts == 0
        assert snapshot.failure == "deadline"


@pytest.mark.parametrize("cleanup_failure", [False, True])
def test_partial_response_is_retired_before_return(tmp_path, monkeypatch, cleanup_failure):
    retired = Event()
    original_close = HTTPResponse.close

    def partial(handler):
        handler.connection.settimeout(2)
        handler.wfile.write(b"HTTP/1.0 200 OK\r\nContent-Length: 64\r\n\r\n" + b"x" * 64)
        handler.wfile.flush()
        try:
            if handler.connection.recv(1) == b"":
                retired.set()
        except ConnectionResetError:
            retired.set()
        except TimeoutError:
            return

    def close_then_fail(response):
        original_close(response)
        raise OSError("PRIVATE-PARTIAL-CLOSE")

    with WireReceiver([partial]) as receiver:
        owner = owned_run(tmp_path, receiver)
        if cleanup_failure:
            monkeypatch.setattr(HTTPResponse, "close", close_then_fail)
        with pytest.raises(RequestPolicyError), owner:
            with pytest.raises(RequestPolicyError) as caught:
                owned_client(receiver, owner, limit=1).get_json("/owned")
            # Retain traceback so finalization cannot disguise missing cleanup.
            error = caught.value
            assert type(error) is (TransportCleanupError if cleanup_failure else RequestPolicyError)
            assert error.reason == "response_limit"
            assert error.details == {}
            if cleanup_failure:
                assert type(error.initiating) is RequestPolicyError
                assert error.initiating.reason == "response_limit"
                assert tuple(map(str, error.cleanup_errors)) == (
                    "Controlled upstream transport cleanup failed.",
                )
            assert retired.wait(2), "Partial response resource remained open after caller return"
        snapshot = owner.run.snapshot()
        assert (receiver.contacts, snapshot.transport_entries, snapshot.consumed_body_bytes) == (
            1,
            1,
            2,
        )
        assert snapshot.active == snapshot.pending_receipts == 0
        assert snapshot.failure == "response_limit"
