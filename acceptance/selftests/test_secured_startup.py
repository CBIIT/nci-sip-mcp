"""An adapter setup error reports the first startup failure without dumping the child log."""

import errno
import json
import os
import re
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
MAX_PORT = 65535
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
    assert 1 <= evidence["assigned_port"] <= MAX_PORT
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
    assert evidence["adapter_stages"] == []


def test_an_adapter_bind_error_is_reported_with_its_stage_and_errno(compliant, monkeypatch):
    with unreachable_port() as port:
        conftest = compliant.path / "tests/conftest.py"
        with conftest.open("a", encoding="utf-8") as stream:
            stream.write(
                "\n@pytest.fixture(autouse=True)\n"
                "def assign_held_port(request, monkeypatch):\n"
                f"    monkeypatch.setattr(request.module, '_port', lambda: {port})\n"
                "    def refuse_probe(*args, **kwargs):\n"
                "        raise request.module.httpx2.ConnectError('controlled unavailable probe')\n"
                "    monkeypatch.setattr(request.module.httpx2, 'get', refuse_probe)\n"
            )
        evidence = _setup_failure(compliant, monkeypatch, sys.executable, str(ADAPTER))
    assert evidence["reason"] == "process-exited"
    assert evidence["assigned_port"] == port
    assert evidence["exit_code"] == UVICORN_STARTUP_FAILURE
    stages = evidence["adapter_stages"]
    assert [entry["stage"] for entry in stages] == [
        "adapter-entered",
        "settings-loaded",
        "application-created",
        "bind-error",
    ]
    assert stages[-1]["errno"] == errno.EADDRINUSE
    stamps = [evidence["launch_ns"], *(entry["ns"] for entry in stages), evidence["failure_ns"]]
    assert stamps == sorted(stamps)


def test_a_stalled_health_response_keeps_the_transport_exception(compliant, monkeypatch):
    # The test owns a listening socket but never sends a response. The copied suite has
    # budget for one real probe, then its controlled clock reaches the startup deadline.
    adapter = compliant.path / "waits_for_teardown.py"
    adapter.write_text("from threading import Event\nEvent().wait()\n", encoding="utf-8")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        conftest = compliant.path / "tests/conftest.py"
        with conftest.open("a", encoding="utf-8") as stream:
            stream.write(
                "\nfrom types import SimpleNamespace\n"
                "\n@pytest.fixture(autouse=True)\n"
                "def observe_one_health_probe(request, monkeypatch):\n"
                "    module = request.module\n"
                "    clock = iter((0, 1, 16))\n"
                f"    monkeypatch.setattr(module, '_port', lambda: {port})\n"
                "    monkeypatch.setattr(module, 'time', SimpleNamespace(\n"
                "        time=module.time.time, monotonic_ns=module.time.monotonic_ns,\n"
                "        monotonic=lambda: next(clock), sleep=lambda _: None,\n"
                "    ))\n"
            )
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
                release.wait(15)
                return
            status = 421 if self.headers["Host"] == "untrusted.example" else 200
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            state = "ready" if self.path == "/ready" else "ok"
            self.wfile.write(json.dumps({"status": state}).encode())

    adapter = compliant.path / "waits_for_teardown.py"
    adapter.write_text("from threading import Event\nEvent().wait()\n", encoding="utf-8")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        conftest = compliant.path / "tests/conftest.py"
        with conftest.open("a", encoding="utf-8") as stream:
            stream.write(
                "\n@pytest.fixture(autouse=True)\n"
                "def assign_listening_port(request, monkeypatch):\n"
                f"    monkeypatch.setattr(request.module, '_port', lambda: {server.server_port})\n"
            )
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


# Settings retain the real adapter port contract; only the child test's actual bind uses port 0.
# The real server reports that bind via a pipe before the parent sends a signal.
ADAPTER_CONTROL = """
import runpy, sys
from pathlib import Path
import uvicorn

original_config = uvicorn.Config.__init__
original_notice = uvicorn.Server._log_started_message

def config(self, *args, **kwargs):
    return original_config(self, *args, **(kwargs | {'port': 0}))

def notice(self, listeners):
    original_notice(self, listeners)
    print(listeners[0].getsockname()[1], flush=True)

uvicorn.Config.__init__ = config
uvicorn.Server._log_started_message = notice
sys.path.insert(0, str(Path(sys.argv[1]).parent))
runpy.run_path(sys.argv[1], run_name='__main__')
"""


def _adapter_outcome(tmp_path, workers):
    environment = server_environment("fixture", tmp_path / "data", "http://127.0.0.1:9")
    environment.update(WEB_CONCURRENCY=workers, NCI_SIP_TEST_HTTP_PORT="8081")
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


def test_furnished_adapter_exits_cleanly_on_sigint_after_readiness(tmp_path):
    health, status, stderr = _adapter_outcome(tmp_path, "1")
    assert (health, status) == (200, 0), stderr
