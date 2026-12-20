"""The default upstream opener sends HTTP only after certificate verification."""

import ssl
from urllib.error import URLError
from urllib.request import Request

import pytest
from http_receiver import WireReceiver, tls_certificate

from nci_sip_mcp.http_client import build_upstream_opener


@pytest.mark.parametrize(
    ("address", "trusted", "accepted"),
    [
        pytest.param("127.0.0.1", False, False, id="untrusted"),
        pytest.param("127.0.0.2", True, False, id="trusted-wrong-host"),
        pytest.param("127.0.0.1", True, True, id="trusted-right-host"),
    ],
)
def test_default_opener_verifies_certificate_before_sending_http(
    tmp_path, monkeypatch, address, trusted, accepted
):
    server_dir = tmp_path / "server"
    server_dir.mkdir()
    server_context, server_certificate = tls_certificate(server_dir, address=address)
    # Each row gets its own trust roots. The untrusted row trusts a different certificate.
    trust_certificate = server_certificate if trusted else tls_certificate(tmp_path)[1]
    monkeypatch.setenv("SSL_CERT_FILE", str(trust_certificate))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    opener = build_upstream_opener()

    with WireReceiver(tls=server_context) as receiver:
        request = Request(receiver.origin + "/probe")  # noqa: S310 - owned loopback HTTPS
        if accepted:
            with opener.open(request, timeout=2) as response:
                assert response.read() == b'{"ok": true}'
        else:
            with pytest.raises(URLError) as refused:
                opener.open(request, timeout=2)
            assert isinstance(refused.value.reason, ssl.SSLCertVerificationError)

    assert receiver.contacts == 1
    assert [(method, path) for method, path, _, _ in receiver.requests] == (
        [("GET", "/probe")] if accepted else []
    )
