"""An adapter setup error reports the first startup failure without dumping the child log."""

import errno
import json
import os
import re
import runpy
import shlex
import shutil
import signal
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from selectors import EVENT_READ, DefaultSelector
from threading import Event, Thread

import httpx2
import pytest

from conftest import STAND_IN, SUITE, unreachable_port
from nci_sip_acceptance.client import server_environment

pytest_plugins = ["pytester"]

NODE = (
    "tests/test_permissions.py::test_public_probes_reveal_only_status_and_reject_an_untrusted_host"
)
ADAPTER = SUITE.parents[1] / "scripts" / "permissions_fixture.py"
EARLY_EXIT = 17
UVICORN_STARTUP_FAILURE = 3


def _setup_failure(suite, monkeypatch, *command, transport_error=None):
    shutil.copyfile(SUITE / "test_permissions.py", suite.path / "tests/test_permissions.py")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_SECURITY_SERVER", shlex.join(command))
    result = suite.runpytest_subprocess(NODE, "-p", STAND_IN, "-p", "no:cacheprovider", timeout=60)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.assert_outcomes(errors=1)
    output = result.stdout.str() + result.stderr.str()
    assert "PRIVATE-STARTUP-CANARY" not in output
    if transport_error is not None:
        assert re.search(rf"^E +httpx2\.{transport_error}:", output, re.M)
        assert "E       RuntimeError: Secured fixture adapter did not become ready" not in output
    diagnostic = re.search(r"^E +Secured fixture startup: (.+)$", output, re.M)
    assert diagnostic, "secured setup did not report structured startup evidence"
    evidence = json.loads(diagnostic[1])
    assert evidence["launch_ns"] <= evidence["failure_ns"]
    return evidence


def test_a_child_exit_is_reported_before_teardown_without_raw_output(compliant, monkeypatch):
    adapter = compliant.path / "exits_before_readiness.py"
    adapter.write_text(
        f"import sys; sys.stderr.write('PRIVATE-STARTUP-CANARY\\n'); sys.exit({EARLY_EXIT})",
        encoding="utf-8",
    )
    evidence = _setup_failure(compliant, monkeypatch, sys.executable, str(adapter))
    assert evidence["reason"] == "process-exited"
    assert evidence["exit_code"] == EARLY_EXIT
    assert evidence["assigned_port"] is None
    assert evidence["first_probe"] is evidence["last_probe"] is None
    assert evidence["adapter_stages"] == []


@pytest.mark.parametrize(
    ("operation", "stage", "error"),
    [
        ("socket.socket", "socket-error", errno.EMFILE),
        ("socket.socket.getsockname", "socket-address-error", errno.EBADF),
    ],
    ids=["socket-allocation", "bound-address"],
)
def test_adapter_socket_failures_are_reported_with_stage_and_errno(
    compliant, monkeypatch, operation, stage, error
):
    control = (
        "import runpy, socket, sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(sys.argv[1]).parent))\n"
        "adapter = runpy.run_path(sys.argv[1])\n"
        "def refused(*args, **kwargs):\n"
        f"    raise OSError({error}, 'PRIVATE-STARTUP-CANARY')\n"
        f"{operation} = refused\n"
        "adapter['main']()\n"
    )
    evidence = _setup_failure(compliant, monkeypatch, sys.executable, "-c", control, str(ADAPTER))
    assert evidence["reason"] == "process-exited"
    assert evidence["assigned_port"] is None
    assert evidence["first_probe"] is evidence["last_probe"] is None
    stages = evidence["adapter_stages"]
    assert stages[0]["stage"] == "adapter-entered"
    assert evidence["exit_code"] == UVICORN_STARTUP_FAILURE
    assert [entry["stage"] for entry in stages] == ["adapter-entered", stage]
    assert stages[-1]["errno"] == error


def test_an_adapter_bind_error_is_reported_with_its_stage_and_errno(compliant, monkeypatch):
    with unreachable_port() as port:
        control = (
            "import runpy, socket, sys\nfrom pathlib import Path\n"
            "bind = socket.socket.bind\n"
            "def bind_held_port(listener, address):\n"
            f"    return bind(listener, ('127.0.0.1', {port}) if address == ('127.0.0.1', 0) "
            "else address)\n"
            "socket.socket.bind = bind_held_port\n"
            "sys.path.insert(0, str(Path(sys.argv[1]).parent))\n"
            "runpy.run_path(sys.argv[1], run_name='__main__')\n"
        )
        evidence = _setup_failure(
            compliant, monkeypatch, sys.executable, "-c", control, str(ADAPTER)
        )
    assert evidence["reason"] == "process-exited"
    assert evidence["assigned_port"] is None
    assert evidence["exit_code"] == UVICORN_STARTUP_FAILURE
    stages = evidence["adapter_stages"]
    assert [entry["stage"] for entry in stages] == ["adapter-entered", "bind-error"]
    assert stages[-1]["errno"] == errno.EADDRINUSE
    stamps = [evidence["launch_ns"], *(entry["ns"] for entry in stages), evidence["failure_ns"]]
    assert stamps == sorted(stamps)


def test_an_adapter_listen_error_is_reported_with_its_stage_and_errno(compliant, monkeypatch):
    control = (
        "import errno, runpy, socket, sys\nfrom pathlib import Path\n"
        "def refused(listener, backlog):\n"
        "    raise OSError(errno.EACCES, 'PRIVATE-STARTUP-CANARY')\n"
        "socket.socket.listen = refused\n"
        "sys.path.insert(0, str(Path(sys.argv[1]).parent))\n"
        "runpy.run_path(sys.argv[1], run_name='__main__')\n"
    )
    evidence = _setup_failure(compliant, monkeypatch, sys.executable, "-c", control, str(ADAPTER))
    assert evidence["reason"] == "process-exited"
    assert evidence["assigned_port"] is None
    assert evidence["first_probe"] is evidence["last_probe"] is None
    assert evidence["exit_code"] == UVICORN_STARTUP_FAILURE
    stages = evidence["adapter_stages"]
    assert [entry["stage"] for entry in stages] == [
        "adapter-entered",
        "settings-loaded",
        "application-created",
        "listen-error",
    ]
    assert stages[-1]["errno"] == errno.EACCES


def test_an_adapter_publish_error_is_reported_with_its_stage_and_errno(compliant, monkeypatch):
    control = (
        "import errno, os, runpy, sys\nfrom pathlib import Path\n"
        "replace = Path.replace\n"
        "def refused(path, destination):\n"
        "    if destination == Path(os.environ['NCI_SIP_TEST_HTTP_ENDPOINT_FILE']):\n"
        "        raise OSError(errno.ENOSPC, 'PRIVATE-STARTUP-CANARY')\n"
        "    return replace(path, destination)\n"
        "Path.replace = refused\n"
        "sys.path.insert(0, str(Path(sys.argv[1]).parent))\n"
        "runpy.run_path(sys.argv[1], run_name='__main__')\n"
    )
    evidence = _setup_failure(compliant, monkeypatch, sys.executable, "-c", control, str(ADAPTER))
    assert evidence["reason"] == "process-exited"
    assert evidence["assigned_port"] is None
    assert evidence["first_probe"] is evidence["last_probe"] is None
    assert evidence["exit_code"] == UVICORN_STARTUP_FAILURE
    stages = evidence["adapter_stages"]
    assert [entry["stage"] for entry in stages] == [
        "adapter-entered",
        "settings-loaded",
        "application-created",
        "listening",
        "publish-error",
    ]
    assert stages[-1]["errno"] == errno.ENOSPC


def test_failed_lifespan_exits_without_publishing_a_port(compliant, monkeypatch):
    witness = compliant.path / "lifespan-saw-publication"
    control = (
        "import os, runpy, sys\nfrom contextlib import asynccontextmanager\n"
        "from pathlib import Path\nfrom starlette.applications import Starlette\n"
        "from nci_sip_mcp import transport\n"
        "@asynccontextmanager\n"
        "async def fail_startup(app):\n"
        "    endpoint = Path(os.environ['NCI_SIP_TEST_HTTP_ENDPOINT_FILE'])\n"
        "    Path(sys.argv[2]).write_text(str(endpoint.exists()))\n"
        "    raise RuntimeError('PRIVATE-STARTUP-CANARY')\n"
        "    yield\n"
        "transport.create_http_app = lambda settings: Starlette(lifespan=fail_startup)\n"
        "sys.path.insert(0, str(Path(sys.argv[1]).parent))\n"
        "runpy.run_path(sys.argv[1], run_name='__main__')\n"
    )
    evidence = _setup_failure(
        compliant, monkeypatch, sys.executable, "-c", control, str(ADAPTER), str(witness)
    )
    assert witness.read_text() == "False"
    assert evidence["reason"] == "process-exited"
    assert evidence["assigned_port"] is None
    assert evidence["first_probe"] is evidence["last_probe"] is None
    assert evidence["exit_code"] == UVICORN_STARTUP_FAILURE


def _publishing_adapter(suite, port):
    adapter = suite.path / "waits_for_teardown.py"
    adapter.write_text(
        "import os\nfrom pathlib import Path\nfrom tempfile import NamedTemporaryFile\n"
        "from threading import Event\n"
        "endpoint = Path(os.environ['NCI_SIP_TEST_HTTP_ENDPOINT_FILE'])\n"
        "with NamedTemporaryFile(mode='w', dir=endpoint.parent, delete=False) as stream:\n"
        f"    stream.write({str(port)!r})\n"
        "    temporary = Path(stream.name)\n"
        "temporary.replace(endpoint)\n"
        "Event().wait()\n",
        encoding="utf-8",
    )
    return adapter


def test_a_stalled_health_response_keeps_the_transport_exception(compliant, monkeypatch):
    # The test owns a listening socket but never sends a response.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        adapter = _publishing_adapter(compliant, port)
        evidence = _setup_failure(
            compliant, monkeypatch, sys.executable, str(adapter), transport_error="ReadTimeout"
        )
    assert evidence["reason"] == "probe-error"
    assert evidence["exit_code"] is None
    assert evidence["assigned_port"] == port
    assert evidence["first_probe"] == evidence["last_probe"]
    assert evidence["last_probe"]["status"] == "ReadTimeout"
    assert evidence["launch_ns"] <= evidence["last_probe"]["ns"] <= evidence["failure_ns"]


def test_health_read_timeout_does_not_retry_a_recovering_endpoint(compliant, monkeypatch):
    release, stalled = Event(), Event()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path == "/health" and not stalled.is_set():
                stalled.set()
                release.wait()
                return
            status = 421 if self.headers["Host"] == "untrusted.example" else 200
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            state = "ready" if self.path == "/ready" else "ok"
            self.wfile.write(json.dumps({"status": state}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        adapter = _publishing_adapter(compliant, server.server_port)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            evidence = _setup_failure(
                compliant, monkeypatch, sys.executable, str(adapter), transport_error="ReadTimeout"
            )
            assert evidence["last_probe"]["status"] == "ReadTimeout"
            assert requests == ["/health"]
        finally:
            release.set()
            server.shutdown()
            thread.join()


# Signal only after the actual server starts accepting on the published socket.
ADAPTER_CONTROL = """
import os, runpy, sys
from pathlib import Path
import uvicorn

original_startup = uvicorn.Server.startup

async def startup(self, sockets=None):
    await original_startup(self, sockets)
    if self.started:
        print(Path(os.environ['NCI_SIP_TEST_HTTP_ENDPOINT_FILE']).read_text(), flush=True)

uvicorn.Server.startup = startup
sys.path.insert(0, str(Path(sys.argv[1]).parent))
runpy.run_path(sys.argv[1], run_name='__main__')
"""


def _adapter_outcome(tmp_path, workers):
    environment = server_environment("fixture", tmp_path / "data", "http://127.0.0.1:9")
    endpoint = tmp_path / "endpoint"
    environment.update(WEB_CONCURRENCY=workers, NCI_SIP_TEST_HTTP_ENDPOINT_FILE=str(endpoint))
    authority = tmp_path / "authority.json"
    authority.write_text('{"tokens": {}, "policies": {}}', encoding="utf-8")
    environment["NCI_SIP_TEST_AUTHORITY_FILE"] = os.fspath(authority)
    with subprocess.Popen(  # noqa: S603 - furnished adapter, owned subprocess and synthetic inputs
        [sys.executable, "-c", ADAPTER_CONTROL, str(ADAPTER)],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            with DefaultSelector() as ready:
                ready.register(child.stdout, EVENT_READ)
                assert ready.select(20), "adapter neither published its listener nor exited"
                port = child.stdout.readline().strip()
            health = None
            if port:
                health = httpx2.get(f"http://127.0.0.1:{int(port)}/health", timeout=3).status_code
                child.send_signal(signal.SIGINT)
            _, stderr = child.communicate(timeout=10)
            return health, child.returncode, stderr
        finally:
            if child.poll() is None:
                child.kill()


def test_furnished_adapter_refuses_multiple_workers_without_listening(tmp_path):
    health, status, stderr = _adapter_outcome(tmp_path, "2")
    assert (health, status) == (None, UVICORN_STARTUP_FAILURE), stderr
    assert not (tmp_path / "endpoint").exists()
    log = tmp_path / "adapter.log"
    log.write_text(stderr, encoding="utf-8")
    stages = runpy.run_path(str(SUITE / "test_permissions.py"))["_adapter_stages"](log)
    assert [entry["stage"] for entry in stages] == [
        "adapter-entered",
        "settings-loaded",
        "application-created",
        "workers-refused",
    ]
    assert isinstance(stages[-1]["ns"], int)


def test_furnished_adapter_exits_cleanly_on_sigint_after_readiness(tmp_path):
    health, status, stderr = _adapter_outcome(tmp_path, "1")
    assert (health, status) == (200, 0), stderr
