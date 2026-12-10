"""The harness accepts only a private numeric publication from its owned adapter."""

import os
import runpy
import shlex
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import SUITE
from nci_sip_acceptance.secured_adapter import read_endpoint


@pytest.mark.parametrize("record,port", [("1", 1), ("65535", 65535), ("00080", 80)])
def test_port_bounds_and_leading_zeroes_still_build_only_a_loopback_url(tmp_path, record, port):
    """Valid boundary records need no listener to validate their independent wire grammar."""
    path = tmp_path / "endpoint"
    path.write_text(record, encoding="ascii")
    path.chmod(0o600)
    assert read_endpoint(path) == f"http://127.0.0.1:{port}"


def test_the_opened_private_record_is_read_once_even_if_its_name_disappears(tmp_path, monkeypatch):
    """Unlink after open: permissions and port come from the same retained file."""
    path = tmp_path / "endpoint"
    path.write_text("12345", encoding="ascii")
    path.chmod(0o600)
    original_open = Path.open

    def unlink_after_open(file, *args, **kwargs):
        stream = original_open(file, *args, **kwargs)
        if file == path:
            file.unlink()
        return stream

    with monkeypatch.context() as changed:
        changed.setattr(Path, "open", unlink_after_open)
        assert read_endpoint(path) == "http://127.0.0.1:12345"
    assert not path.exists()


@pytest.fixture
def permission_fixture():
    return runpy.run_path(str(SUITE / "test_permissions.py"))


def published_child(tmp_path, content, mode=0o600):
    child = tmp_path / "publish.py"
    child.write_text(
        "import os, signal\nfrom pathlib import Path\nfrom tempfile import NamedTemporaryFile\n"
        f"Path({str(tmp_path / 'child.pid')!r}).write_text(str(os.getpid()))\n"
        "endpoint = Path(os.environ['NCI_SIP_TEST_HTTP_ENDPOINT_FILE'])\n"
        "with NamedTemporaryFile(mode='w', dir=endpoint.parent, delete=False) as output:\n"
        f"    output.write({content!r})\n"
        f"    os.fchmod(output.fileno(), {mode})\n"
        "    temporary = Path(output.name)\n"
        "temporary.replace(endpoint)\n"
        "signal.pause()\n"
    )
    return SimpleNamespace(security_server=shlex.join([sys.executable, str(child)]))


@pytest.mark.parametrize(
    "content",
    ["", "0", "65536", "-1", "+80", "80\n", "80 ", " 80", "1.5", "٨٠", "http://other:80"],
)
def test_invalid_port_publication_is_rejected_before_any_http_request(
    permission_fixture, tmp_path, monkeypatch, content
):
    """Given an invalid port record, no URL or HTTP request may be derived from it."""
    requested = []

    def forbidden_request(*args, **kwargs):
        requested.append((args, kwargs))
        raise AssertionError("HTTP requested before validating the adapter port record")

    monkeypatch.setattr(permission_fixture["httpx2"], "get", forbidden_request)
    target = published_child(tmp_path, content)
    upstream = SimpleNamespace(url="http://127.0.0.1:9")
    fixture = permission_fixture["secured_server"].__wrapped__(target, upstream, tmp_path)
    with closing(fixture), pytest.raises(ValueError, match="invalid secured adapter port record"):
        next(fixture)
    assert requested == []
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "child.pid").read_text()), 0)


def test_public_port_record_is_rejected_before_any_http_request(
    permission_fixture, tmp_path, monkeypatch
):
    """A non-private publication is a contract failure even when the port is numeric."""
    requested = []

    def forbidden_request(*args, **kwargs):
        requested.append((args, kwargs))
        raise AssertionError("HTTP requested before validating port file permissions")

    monkeypatch.setattr(permission_fixture["httpx2"], "get", forbidden_request)
    target = published_child(tmp_path, "12345", mode=0o644)
    upstream = SimpleNamespace(url="http://127.0.0.1:9")
    fixture = permission_fixture["secured_server"].__wrapped__(target, upstream, tmp_path)
    with closing(fixture), pytest.raises(ValueError, match="owner-only"):
        next(fixture)
    assert requested == []
