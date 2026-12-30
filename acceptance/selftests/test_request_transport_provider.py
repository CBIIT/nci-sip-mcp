"""Production provider contracts observed through HttpClient and real owned sockets."""

import ssl
from collections.abc import Callable
from contextlib import contextmanager
from http.client import HTTPSConnection
from importlib import import_module, util
from urllib.error import URLError
from urllib.request import HTTPSHandler, Request

import pytest
from http_receiver import PRODUCT_USER_AGENT, WireReceiver, tls_certificate

from nci_sip_acceptance.request_authorization import Authorization, Limits, RequestGrant
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_acceptance.request_transport import TransportCleanupError
from nci_sip_mcp import http_client
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.http_client import (
    HttpClient,
    RequestPolicyError,
    UpstreamError,
    UpstreamUnavailableError,
)
from nci_sip_mcp.invocation import call

TLS_URL = "https://tls.example/owned"
SANITIZED_TLS_MESSAGE = "Controlled upstream certificate verification failed."


def provider(run):
    name = "nci_sip_acceptance.request_transport"
    assert util.find_spec(name) is not None, "The authorized production HTTP provider must exist"
    return import_module(name).ControlledHttpPolicy(run)


class EnteredTransport:
    timeout_seconds = 1

    @property
    def refused_before_entry(self):
        return False

    def __call__(self):
        pass

    def invoke[T](self, *, admit: Callable[[], None], operation: Callable[[], T]) -> T:
        admit()
        return operation()


def https_owner(tmp_path):
    grant = RequestGrant("GET", TLS_URL, (("accept", "application/json"),))
    owner = SupervisedRun.create(
        Authorization((grant,), Limits(response_bytes=64, total_bytes=8194), "a" * 64),
        tmp_path,
    )
    return owner


def direct_exchange(owner):
    request = Request("https://tls.example/owned", headers={"Accept": "application/json"})
    with provider(owner.run).request(request) as controlled:
        return controlled.exchange(
            timeout_seconds=1,
            response_limit=64,
            on_start=EnteredTransport(),
        )


def exception_links(error):
    links = [error.__cause__, error.__context__]
    if isinstance(error, URLError):
        links.append(error.reason)
    if isinstance(error, TransportCleanupError):
        links.extend([error.initiating, *error.cleanup_errors])
    if isinstance(error, BaseExceptionGroup):
        links.extend(error.exceptions)
    return [linked for linked in links if isinstance(linked, BaseException)]


def exception_chain(error):
    pending = [error]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend(exception_links(current))


def assert_sanitized_tls_chain(error):
    retained_certificate_messages = [
        linked.args
        for linked in exception_chain(error)
        if isinstance(linked, ssl.SSLCertVerificationError)
        and linked.args != (SANITIZED_TLS_MESSAGE,)
    ]
    assert retained_certificate_messages == []


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    "authorized_target,wire_target",
    [
        ("/owned?raw=a%20b&x=1", "/owned?raw=a%20b&x=1"),
        ("/owned?", "/owned?"),
        ("?raw=a%20b&x=1", "/?raw=a%20b&x=1"),
        ("?", "/?"),
    ],
)
def test_exact_authorized_request_reaches_owned_receiver(
    tmp_path, monkeypatch, method, authorized_target, wire_target
):
    with WireReceiver() as receiver, WireReceiver() as proxy:
        for name in (
            "http_proxy",
            "HTTP_PROXY",
            "https_proxy",
            "HTTPS_PROXY",
            "all_proxy",
            "ALL_PROXY",
        ):
            monkeypatch.setenv(name, proxy.origin)
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.setenv(name, "")
        headers = (("accept", "application/json"), ("user-agent", PRODUCT_USER_AGENT))
        body = None
        if method == "POST":
            headers += (("content-type", "application/json"),)
            body = b'{"query": "alpha"}'
        grant = RequestGrant(method, receiver.origin + authorized_target, headers, body)
        owner = SupervisedRun.create(
            Authorization((grant,), Limits(response_bytes=64, total_bytes=8194), "a" * 64), tmp_path
        )
        with owner:
            client = HttpClient(
                receiver.origin,
                label="owned",
                max_attempts=1,
                timeout_seconds=1,
                retry_backoff_seconds=0,
                max_response_bytes=64,
                size_bound="owned",
                request_policy=provider(owner.run),
                user_agent=PRODUCT_USER_AGENT,
            )
            result = (
                client.get_json(authorized_target)
                if method == "GET"
                else client.post_json(authorized_target, {"query": "alpha"})
            )
        assert result == {"ok": True}
        assert receiver.contacts == 1
        assert proxy.contacts == 0
        assert len(receiver.requests) == 1
        actual_method, target, physical, actual_body = receiver.requests[0]
        expected_headers = [
            *headers,
            ("host", receiver.origin.removeprefix("http://")),
            ("accept-encoding", "identity"),
            ("connection", "close"),
        ]
        if body is not None:
            expected_headers.append(("content-length", "18"))
        assert (actual_method, target, actual_body) == (method, wire_target, body or b"")
        assert sorted((key.lower(), value) for key, value in physical) == sorted(expected_headers)
        snapshot = owner.run.snapshot()
        assert (
            snapshot.logical,
            snapshot.attempts,
            snapshot.transport_entries,
            snapshot.consumed_body_bytes,
        ) == (
            1,
            1,
            1,
            12,
        )


class MutatingPolicy:
    def __init__(self, policy, other):
        self.policy, self.other = policy, other

    @contextmanager
    def request(self, request):
        with self.policy.request(request) as controlled:
            request.full_url = self.other + "/changed"
            request.method, request.data = "POST", b"changed"
            request.headers.clear()
            request.add_unredirected_header("Authorization", "PRIVATE-MUTATION")
            yield controlled


def test_admitted_snapshot_keeps_wire_request_truthful(tmp_path):
    with WireReceiver() as receiver, WireReceiver() as other:
        grant = RequestGrant(
            "GET",
            receiver.origin + "/owned",
            (("accept", "application/json"), ("user-agent", PRODUCT_USER_AGENT)),
        )
        owner = SupervisedRun.create(Authorization((grant,), Limits(), "a" * 64), tmp_path)
        with owner:
            client = HttpClient(
                receiver.origin,
                label="owned",
                timeout_seconds=1,
                max_attempts=1,
                retry_backoff_seconds=0,
                max_response_bytes=64,
                size_bound="owned",
                request_policy=MutatingPolicy(provider(owner.run), other.origin),
                user_agent=PRODUCT_USER_AGENT,
            )
            assert client.get_json("/owned") == {"ok": True}
        assert (receiver.contacts, other.contacts) == (1, 0)
        method, target, fields, body = receiver.requests[0]
        assert (method, target, body) == ("GET", "/owned", b"")
        assert "authorization" not in {name.lower() for name, _ in fields}


@pytest.mark.parametrize("prior_reason", [None, "response_limit"])
@pytest.mark.parametrize("field", ["method", "url", "headers", "data", "duplicate"])
def test_unmatched_request_refuses_before_logical_admission(tmp_path, field, prior_reason):
    with WireReceiver() as receiver:
        grant = RequestGrant(
            "GET", receiver.origin + "/owned?x=1", (("accept", "application/json"),)
        )
        owner = SupervisedRun.create(Authorization((grant,), Limits(), "a" * 64), tmp_path)
        request = Request(grant.url, headers={"Accept": "application/json"})  # noqa: S310 - owned HTTP
        changes = {"method": "POST", "url": receiver.origin + "/owned?x=2", "data": b"changed"}
        if field in changes:
            setattr(request, "full_url" if field == "url" else field, changes[field])
        elif field == "headers":
            request.add_header("X-Extra", "ungranted")
        else:
            request.add_unredirected_header("Accept", "application/json")
        with pytest.raises(RequestPolicyError), owner:
            if prior_reason:
                with pytest.raises(RequestPolicyError):
                    owner.run.refuse(prior_reason)
            with pytest.raises(RequestPolicyError) as caught, provider(owner.run).request(request):
                pytest.fail("Unmatched requests must never be admitted")
            assert caught.value.reason == (prior_reason or "authorization")
            assert caught.value.details == {}
        snapshot = owner.run.snapshot()
        assert snapshot.failure == (prior_reason or "authorization")
        assert (
            receiver.contacts,
            snapshot.logical,
            snapshot.attempts,
            snapshot.transport_entries,
        ) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    "name",
    [
        "Host",
        "Content-Length",
        "Transfer-Encoding",
        "Connection",
        "Proxy-Authorization",
        "Proxy-Connection",
        "Expect",
        "Upgrade",
        "TE",
        "Trailer",
        "Accept-Encoding",
        "Cookie",
    ],
)
def test_transport_headers_are_refused_even_when_granted(tmp_path, name):
    with WireReceiver() as receiver:
        grant = RequestGrant("GET", receiver.origin + "/owned", ((name, "override"),))
        owner = SupervisedRun.create(Authorization((grant,), Limits(), "a" * 64), tmp_path)
        request = Request(grant.url, headers={name: "override"})  # noqa: S310 - owned HTTP
        with pytest.raises(RequestPolicyError), owner, provider(owner.run).request(request):
            pytest.fail("Transport framing overrides must never be admitted")
        assert receiver.contacts == owner.run.snapshot().logical == 0


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("same_origin", [False, True])
def test_redirect_never_moves_credentials_or_exposes_private_fields(tmp_path, status, same_origin):
    secret = "synthetic-private-credential"  # noqa: S105 - synthetic loopback fixture only
    with WireReceiver() as receiver, WireReceiver() as other:
        destination = (receiver.origin if same_origin else other.origin) + "/outside?PRIVATE-QUERY"
        receiver.replies.append(
            (
                f"HTTP/1.1 {status} PRIVATE-STATUS\r\nLocation: {destination}\r\n"
                "Content-Length: 0\r\n\r\n"
            ).encode()
        )
        grant = RequestGrant(
            "GET",
            receiver.origin + "/allowed",
            (
                ("accept", "application/json"),
                ("authorization", secret),
                ("user-agent", PRODUCT_USER_AGENT),
                ("x-correlation-id", "policy-test"),
            ),
            credential_origin=receiver.origin + "/allowed",
        )
        owner = SupervisedRun.create(Authorization((grant,), Limits(), "a" * 64), tmp_path)
        with correlated("policy-test"), owner:
            client = HttpClient(
                receiver.origin,
                label="owned",
                timeout_seconds=1,
                max_attempts=3,
                retry_backoff_seconds=0,
                max_response_bytes=64,
                size_bound="owned",
                credentials={"Authorization": secret},
                request_policy=provider(owner.run),
                user_agent=PRODUCT_USER_AGENT,
            )
            result = call("controlled-http", lambda: client.get_json("/allowed"))
        assert result == {
            "error": {
                "code": "upstream_unavailable",
                "message": "Controlled upstream request refused. Do not repeat the call; "
                "contact the service operator to review the request.",
                "correlationId": "policy-test",
            }
        }
        assert (receiver.contacts, other.contacts, owner.run.snapshot().attempts) == (1, 0, 1)
        fields = {name.lower(): value for name, value in receiver.requests[0][2]}
        assert fields["authorization"] == secret
        assert receiver.requests[0][1] == "/allowed"
        assert secret not in repr(grant)


@pytest.mark.parametrize(
    "trusted,certificate_address,accepted",
    [
        pytest.param(False, "127.0.0.1", False, id="untrusted"),
        pytest.param(True, "127.0.0.1", True, id="trusted"),
        pytest.param(True, "127.0.0.2", False, id="trusted-wrong-host"),
    ],
)
def test_tls_verification_precedes_credential_http(
    tmp_path, monkeypatch, caplog, trusted, certificate_address, accepted
):
    """Given synthetic TLS trust cases, when connected, then only verified hosts reach HTTP."""
    server_context, certificate = tls_certificate(tmp_path, address=certificate_address)
    if trusted:
        client_context = ssl.create_default_context(cafile=certificate)
        assert client_context.check_hostname is True
        assert client_context.verify_mode == ssl.CERT_REQUIRED
        monkeypatch.setattr(ssl, "_create_default_https_context", lambda: client_context)
    with WireReceiver(tls=server_context) as receiver:
        credential = "synthetic-loopback-only"
        grant = RequestGrant(
            "GET",
            receiver.origin + "/owned",
            (
                ("accept", "application/json"),
                ("authorization", credential),
                ("user-agent", PRODUCT_USER_AGENT),
            ),
            credential_origin=receiver.origin,
        )
        owner = SupervisedRun.create(Authorization((grant,), Limits(), "a" * 64), tmp_path)
        result = None
        with owner:
            client = HttpClient(
                receiver.origin,
                label="owned",
                timeout_seconds=1,
                max_attempts=3,
                retry_backoff_seconds=0,
                max_response_bytes=64,
                size_bound="owned",
                credentials={"Authorization": credential},
                request_policy=provider(owner.run),
                user_agent=PRODUCT_USER_AGENT,
            )
            caplog.set_level("DEBUG", logger="nci_sip_mcp")
            if accepted:
                result = client.get_json("/owned")
            else:
                with pytest.raises(UpstreamError) as caught:
                    client.get_json("/owned")
                assert isinstance(caught.value, UpstreamUnavailableError)
                assert caught.value.details == {"surface": "owned", "attempts": 1}
                assert credential not in str(caught.value) + repr(caught.value.details)
                assert_sanitized_tls_chain(caught.value)
        if accepted:
            assert result == {"ok": True}
        snapshot = owner.run.snapshot()
        assert (snapshot.attempts, snapshot.transport_entries) == (1, 1)
        assert (snapshot.active, snapshot.pending_receipts, snapshot.observation_complete) == (
            0,
            0,
            True,
        )
        assert receiver.contacts == 1
        assert len(receiver.requests) == int(accepted)
        if accepted:
            assert dict(receiver.requests[0][2])["authorization"] == credential
        assert credential not in caplog.text


@pytest.mark.usefixtures("integer_conversion_limit")
def test_default_https_maps_an_unrepresentable_response_length_after_verified_tls(
    tmp_path, monkeypatch
):
    server_context, certificate = tls_certificate(tmp_path)
    client_context = ssl.create_default_context(cafile=certificate)
    assert client_context.check_hostname and client_context.verify_mode == ssl.CERT_REQUIRED
    handler = next(h for h in http_client._OPENER.handlers if isinstance(h, HTTPSHandler))
    # The default opener already exists. Replace just its trust roots, not its HTTPS handler.
    monkeypatch.setattr(handler, "_context", client_context)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    valid = b'HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{"ok": true}'
    malformed = b"HTTP/1.1 200 OK\r\nContent-Length: " + b"9" * 5000 + b'\r\n\r\n{"ok": true}'
    with WireReceiver((valid, malformed), tls=server_context) as receiver:
        client = HttpClient(
            receiver.origin,
            label="owned",
            timeout_seconds=5,
            max_attempts=1,
            retry_backoff_seconds=0,
            max_response_bytes=64,
            size_bound="owned",
            user_agent=PRODUCT_USER_AGENT,
        )
        assert client.get_json("/valid") == {"ok": True}
        with pytest.raises(UpstreamUnavailableError, match="invalid HTTP response"):
            client.get_json("/invalid")
        assert (receiver.contacts, [request[1] for request in receiver.requests]) == (
            2,
            ["/valid", "/invalid"],
        )


def test_provider_does_not_retain_raw_tls_verification_exception(tmp_path, monkeypatch):
    tls_failure = ssl.SSLCertVerificationError("PRIVATE-CERTIFICATE-DETAIL")

    def reject_certificate(_connection):
        raise tls_failure

    monkeypatch.setattr(HTTPSConnection, "connect", reject_certificate)
    owner = https_owner(tmp_path)
    with pytest.raises(ssl.SSLCertVerificationError) as caught, owner:
        direct_exchange(owner)

    assert caught.value.args == (SANITIZED_TLS_MESSAGE,)
    assert_sanitized_tls_chain(caught.value)


def test_tls_cleanup_failure_does_not_retain_raw_certificate_exception(tmp_path, monkeypatch):
    tls_failure = ssl.SSLCertVerificationError("PRIVATE-CERTIFICATE-DETAIL")
    original_close = HTTPSConnection.close

    def reject_certificate(_connection):
        raise tls_failure

    def close_then_fail(connection):
        original_close(connection)
        raise OSError("PRIVATE-CLOSE-DETAIL")

    monkeypatch.setattr(HTTPSConnection, "connect", reject_certificate)
    monkeypatch.setattr(HTTPSConnection, "close", close_then_fail)
    owner = https_owner(tmp_path)
    with pytest.raises(TransportCleanupError) as caught, owner:
        direct_exchange(owner)

    assert type(caught.value) is TransportCleanupError
    assert caught.value.initiating.args == (SANITIZED_TLS_MESSAGE,)
    assert tuple(map(str, caught.value.cleanup_errors)) == (
        "Controlled upstream transport cleanup failed.",
    )
    assert_sanitized_tls_chain(caught.value)
