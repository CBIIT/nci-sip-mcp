"""The harness accepts only a private numeric publication from its owned adapter."""

import asyncio
import errno
import json
import os
import runpy
import shlex
import subprocess
import sys
from contextlib import closing
from http import HTTPStatus
from types import SimpleNamespace

import pytest

from conftest import SUITE
from nci_sip_acceptance import secured_adapter
from nci_sip_acceptance.secured_adapter import published_endpoint, read_endpoint

# A stuck reader must be reaped even when pytest cannot interrupt its open. This is a
# cleanup guard, not a startup target; remeasure the isolated reader if the probe grows.
READER_WATCHDOG_SECONDS = 15


def test_a_private_fifo_is_refused_without_waiting_for_a_writer(tmp_path):
    """Given private regular and FIFO records, reading accepts the port and refuses the FIFO."""
    regular = tmp_path / "regular"
    regular.write_text("12345", encoding="ascii")
    regular.chmod(0o600)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    fifo.chmod(0o600)
    probe = (
        "import sys\nfrom pathlib import Path\n"
        "from nci_sip_acceptance.secured_adapter import read_endpoint\n"
        "regular, fifo = map(Path, sys.argv[1:])\n"
        "print(read_endpoint(regular), flush=True)\n"
        "print('opening FIFO', flush=True)\n"
        "try:\n    read_endpoint(fifo)\n"
        "except ValueError as refused:\n    print(refused)\n"
    )
    try:
        result = subprocess.run(  # noqa: S603 - fixed owned interpreter and fixture paths.
            [sys.executable, "-c", probe, str(regular), str(fifo)],
            capture_output=True,
            text=True,
            check=False,
            timeout=READER_WATCHDOG_SECONDS,
        )
    except subprocess.TimeoutExpired as blocked:
        assert blocked.stdout == b"http://127.0.0.1:12345\nopening FIFO\n"
        pytest.fail("endpoint reader waited for a writer on a nonregular publication")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "http://127.0.0.1:12345",
        "opening FIFO",
        "secured adapter port file must be a regular file",
    ]


@pytest.mark.parametrize("record,port", [("1", 1), ("65535", 65535), ("00080", 80)])
def test_port_bounds_and_leading_zeroes_still_build_only_a_loopback_url(tmp_path, record, port):
    """Valid boundary records need no listener to validate their independent wire grammar."""
    path = tmp_path / "endpoint"
    path.write_text(record, encoding="ascii")
    path.chmod(0o600)
    assert read_endpoint(path) == f"http://127.0.0.1:{port}"


def test_a_symlink_is_not_a_published_port_record(tmp_path):
    """A valid private file outside the publication directory does not validate its link."""
    record = tmp_path / "other-record"
    record.write_text("12345", encoding="ascii")
    record.chmod(0o600)
    publication = tmp_path / "publication"
    publication.mkdir()
    endpoint = publication / "endpoint"
    endpoint.symlink_to(record)

    assert read_endpoint(record) == "http://127.0.0.1:12345"
    with pytest.raises(OSError) as refused:
        read_endpoint(endpoint)
    assert refused.value.errno == errno.ELOOP


def test_dangling_port_link_is_a_publication_refusal_not_a_missing_record(tmp_path):
    endpoint = tmp_path / "endpoint"
    endpoint.symlink_to(tmp_path / "missing")
    child = SimpleNamespace(poll=lambda: None)

    with pytest.raises(OSError) as refused:
        published_endpoint(child, endpoint, deadline=0.0)
    assert refused.value.errno == errno.ELOOP


def test_live_adapter_without_publication_stops_at_the_original_deadline(tmp_path, monkeypatch):
    interval = secured_adapter.PUBLICATION_CHECK_SECONDS
    remaining = interval / 4
    expected_waits = [interval, remaining]
    now = 0.0
    waits = []

    def wait(*, timeout):
        nonlocal now
        waits.append(timeout)
        assert len(waits) <= len(expected_waits), "publication wait continued after the deadline"
        now += timeout
        raise subprocess.TimeoutExpired("adapter", timeout)

    monkeypatch.setattr(secured_adapter, "time", SimpleNamespace(monotonic=lambda: now))
    child = SimpleNamespace(poll=lambda: None, wait=wait)
    deadline = interval + remaining
    with pytest.raises(RuntimeError, match=r"^Secured fixture adapter did not publish its port$"):
        published_endpoint(child, tmp_path / "absent", deadline)
    assert waits == pytest.approx(expected_waits)
    assert now == deadline


def test_the_opened_private_record_is_read_once_even_if_its_name_disappears(tmp_path, monkeypatch):
    """Unlink after open: permissions and port come from the same retained file."""
    path = tmp_path / "endpoint"
    path.write_text("12345", encoding="ascii")
    path.chmod(0o600)
    original_open = os.open

    def unlink_after_open(file, *args, **kwargs):
        descriptor = original_open(file, *args, **kwargs)
        if os.fsdecode(file) == str(path):
            path.unlink()
        return descriptor

    with monkeypatch.context() as changed:
        changed.setattr(os, "open", unlink_after_open)
        assert read_endpoint(path) == "http://127.0.0.1:12345"
    assert not path.exists()


@pytest.fixture
def permission_fixture():
    return runpy.run_path(str(SUITE / "test_permissions.py"))


def published_child(tmp_path, content, mode=0o600):
    child = tmp_path / "publish.py"
    publication = (
        "endpoint.mkdir()\n"
        if content is None
        else (
            "with NamedTemporaryFile(mode='w', dir=endpoint.parent, delete=False) as output:\n"
            f"    output.write({content!r})\n"
            f"    os.fchmod(output.fileno(), {mode})\n"
            "    temporary = Path(output.name)\n"
            "temporary.replace(endpoint)\n"
        )
    )
    child.write_text(
        "import os, signal\nfrom pathlib import Path\nfrom tempfile import NamedTemporaryFile\n"
        f"Path({str(tmp_path / 'child.pid')!r}).write_text(str(os.getpid()))\n"
        "endpoint = Path(os.environ['NCI_SIP_TEST_HTTP_ENDPOINT_FILE'])\n"
        + publication
        + "signal.pause()\n",
        encoding="utf-8",
    )
    return SimpleNamespace(security_server=shlex.join([sys.executable, str(child)]))


@pytest.mark.parametrize(
    "content",
    ["", "0", "65536", "000080", "-1", "+80", "80\n", "80 ", " 80", "1.5", "٨٠", "http://other:80"],
)
def test_invalid_port_publication_is_rejected_before_any_http_request(
    permission_fixture, tmp_path, monkeypatch, content
):
    """Given an invalid port record, no URL or HTTP request may be derived from it."""
    requested = []

    async def forbidden_request(*args, **kwargs):
        requested.append((args, kwargs))
        raise AssertionError("HTTP requested before validating the adapter port record")

    monkeypatch.setattr(permission_fixture["httpx2"].AsyncClient, "get", forbidden_request)
    target = published_child(tmp_path, content)
    upstream = SimpleNamespace(url="http://127.0.0.1:9")
    fixture = permission_fixture["secured_server"].__wrapped__(target, upstream, tmp_path)
    with closing(fixture), pytest.raises(ValueError, match="invalid secured adapter port record"):
        next(fixture)
    assert requested == []
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "child.pid").read_text()), 0)


@pytest.mark.parametrize(
    ("content", "message"), [("12345", "owner-only"), (None, "must be a regular file")]
)
def test_invalid_record_type_or_mode_is_reported_before_http(
    permission_fixture, tmp_path, monkeypatch, content, message
):
    """Wrong record type or access mode fails before any probe and does not retain authority."""
    requested = []

    async def forbidden_request(*args, **kwargs):
        requested.append((args, kwargs))
        raise AssertionError("HTTP requested before validating port file type and permissions")

    monkeypatch.setattr(permission_fixture["httpx2"].AsyncClient, "get", forbidden_request)
    target = published_child(tmp_path, content, mode=0o644)
    upstream = SimpleNamespace(url="http://127.0.0.1:9")
    fixture = permission_fixture["secured_server"].__wrapped__(target, upstream, tmp_path)
    with closing(fixture), pytest.raises(ValueError, match=message) as refused:
        next(fixture)
    (note,) = refused.value.__notes__
    assert note.startswith("Secured fixture startup: ")
    evidence = json.loads(note.removeprefix("Secured fixture startup: "))
    assert evidence["reason"] == "publication-error"
    assert evidence["assigned_port"] is None
    assert evidence["first_probe"] is evidence["last_probe"] is None
    assert requested == []
    assert not (tmp_path / "authority.json").exists()


@pytest.mark.parametrize("pending", [False, True], ids=["late-200", "pending-response"])
def test_health_probe_cannot_outlive_the_startup_deadline(
    permission_fixture, tmp_path, monkeypatch, pending
):
    wait_ready = permission_fixture["_wait_ready"]
    http = permission_fixture["httpx2"]
    now = permission_fixture["time"].monotonic()
    deadline = now + 10.0
    cancelled = []
    log = tmp_path / "adapter.log"
    log.touch()
    monkeypatch.setitem(
        wait_ready.__globals__,
        "time",
        SimpleNamespace(monotonic=lambda: now, monotonic_ns=lambda: int(now * 10**9)),
    )

    def late_response(*args, **kwargs):
        nonlocal now
        now = deadline + 1
        return SimpleNamespace(status_code=200)

    async def get(*args, **kwargs):
        if not pending:
            return late_response()
        loop = asyncio.get_running_loop()
        before = loop.time
        offset = 0.0
        response = loop.create_future()
        # If cancellation is missing, let the read complete at a later virtual tick.
        with monkeypatch.context() as clock:
            clock.setattr(loop, "time", lambda: before() + offset)
            fallback = loop.call_later(12, lambda: response.set_result(late_response()))
            offset = 13.0
            try:
                return await response
            finally:
                fallback.cancel()
                cancelled.append(response.cancelled())

    monkeypatch.setattr(http, "get", late_response)
    monkeypatch.setattr(http.AsyncClient, "get", get)
    child = SimpleNamespace(poll=lambda: None)
    with pytest.raises(http.ReadTimeout, match="startup deadline") as refused:
        wait_ready(child, "http://127.0.0.1:12345", deadline, log, 100 * 10**9)
    assert cancelled == ([True] if pending else [])
    (note,) = refused.value.__notes__
    evidence = json.loads(note.removeprefix("Secured fixture startup: "))
    assert evidence["reason"] == "probe-error"
    assert evidence["first_probe"] == evidence["last_probe"]
    assert evidence["last_probe"]["status"] == "ReadTimeout"


def test_health_probe_keeps_its_deadline_if_descheduled_before_request(
    permission_fixture, monkeypatch
):
    probe = permission_fixture["_health_status"]
    http = permission_fixture["httpx2"]

    async def run_probe():
        loop = asyncio.get_running_loop()
        start = loop.time()
        now = start

        def loop_time():
            nonlocal now
            sample = now
            # The first scheduling-clock read returns the pre-pause time.
            now = max(now, start + 6.0)
            return sample

        async def health(*args, **kwargs):
            nonlocal now
            response = loop.create_future()
            ready = loop.call_at(start + 8.0, response.set_result, SimpleNamespace(status_code=200))
            now = start + 8.0
            try:
                return await response
            finally:
                ready.cancel()

        with monkeypatch.context() as clock:
            clock.setattr(loop, "time", loop_time)
            clock.setitem(probe.__globals__, "time", SimpleNamespace(monotonic=lambda: now))
            clock.setattr(http.AsyncClient, "get", health)
            return await probe("http://127.0.0.1:12345", start + 10.0)

    assert asyncio.run(run_probe()) == HTTPStatus.OK


def test_readiness_can_finish_later_than_one_second_within_the_startup_budget(
    permission_fixture, tmp_path, monkeypatch
):
    """A published port can become ready after the old probe cap without a fresh budget."""
    secured_server = permission_fixture["secured_server"].__wrapped__
    http = permission_fixture["httpx2"]
    time = permission_fixture["time"]
    started = time.monotonic()
    clocks = iter((started,))
    now = started + 10.0
    response_delay = 2.0
    remaining_budget = 5.0
    monkeypatch.setitem(
        secured_server.__globals__,
        "time",
        SimpleNamespace(
            time=time.time,
            monotonic=lambda: next(clocks, now),
            monotonic_ns=time.monotonic_ns,
        ),
    )

    async def health(_client, endpoint, **options):
        nonlocal now
        timeout = options["timeout"]
        assert endpoint == "http://127.0.0.1:12345/health"
        if timeout < response_delay:
            raise http.ReadTimeout("health becomes ready after two seconds")
        assert timeout == pytest.approx(remaining_budget)
        now = started + 10.0 + response_delay
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(http.AsyncClient, "get", health)
    upstream = SimpleNamespace(url="http://127.0.0.1:9")
    with closing(secured_server(published_child(tmp_path, "12345"), upstream, tmp_path)) as fixture:
        assert next(fixture).endpoint == "http://127.0.0.1:12345/mcp"
