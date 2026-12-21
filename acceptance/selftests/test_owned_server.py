"""The server the harness owns is ready when `start` returns and gone when its scope ends."""

import errno
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx2
import pytest
from owned_http import SERVES_HEALTH, WAITS_FOR_SIGNAL
from pdm_launch import pdm_run

from nci_sip_acceptance.client import STOP_SECONDS, OwnedServer, _owned_health, server_environment

# The fixture upstream is never contacted: the tests only start and stop the server.
UPSTREAM = "http://127.0.0.1:9"

# Bound the nested launcher and two server starts; retain at least 3x the measured
# round-trip time in the PR evidence and remeasure when process startup changes.
STDIO_HANDOVER_SECONDS = 30

WITH_CLOSED_STDIN = """
import json, os, sys
from pathlib import Path
import httpx2
from nci_sip_acceptance.client import OwnedServer, server_environment

directory = Path(sys.argv[1])
environment = server_environment('fixture', directory / 'data', 'http://127.0.0.1:9')
settings = {key: value for key, value in environment.items() if key.startswith('NCI_SIP_')}
os.close(0)
with OwnedServer(environment, directory / 'server.log',
                 data_dir=directory / 'data', require_index=False) as owner:
    owner.start(settings)
    first = httpx2.get(f'http://127.0.0.1:{owner.port}/health', timeout=5, trust_env=False)
    owner.restart(settings)
    second = httpx2.get(f'http://127.0.0.1:{owner.port}/health', timeout=5, trust_env=False)
    print(json.dumps([[first.status_code, first.json()], [second.status_code, second.json()]]))
"""


def health(port: int):
    return httpx2.get(f"http://127.0.0.1:{port}/health", timeout=5, trust_env=False).json()


def owned(directory: Path, **options) -> OwnedServer:
    return OwnedServer(
        server_environment("fixture", directory / "data", UPSTREAM),
        directory / "server.log",
        data_dir=directory / "data",
        require_index=False,
        **options,
    )


def settings(directory: Path) -> dict[str, str]:
    environment = server_environment("fixture", directory / "data", UPSTREAM)
    return {key: value for key, value in environment.items() if key.startswith("NCI_SIP_")}


def test_a_closed_stdin_keeps_the_owned_listener_across_restart(tmp_path):
    """A launcher without stdin still owns a usable listener before and after restart."""
    # The shared launcher kills and reaps the owned process group if its deadline fails.
    process = pdm_run(
        "python", "-c", WITH_CLOSED_STDIN, str(tmp_path), timeout=STDIO_HANDOVER_SECONDS
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == [[200, {"status": "ok"}], [200, {"status": "ok"}]]


def test_owned_server_is_reaped_when_the_scope_raises(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch)
    scope_error = KeyError("scope failed")
    try:
        with owned(tmp_path) as server:
            server.start(settings(tmp_path))
            assert health(server.port) == {"status": "ok"}
            raise scope_error
    except KeyError as error:
        assert error is scope_error
    else:
        pytest.fail("the owned server suppressed the scope error")
    assert launched[0][1].poll() is not None


def test_restart_serves_again_and_stop_is_final(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch)
    with owned(tmp_path) as server:
        server.start(settings(tmp_path))
        server.restart(settings(tmp_path))
        assert health(server.port) == {"status": "ok"}
        assert launched[0][1].poll() is not None
        server.stop()
        assert launched[1][1].poll() is not None
        server.stop()


def test_a_server_that_exits_before_readiness_fails_naming_its_log(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch)
    with owned(tmp_path) as server:
        with pytest.raises(
            RuntimeError, match=f"exited before readiness; see {tmp_path}/server.log"
        ):
            server.start(settings(tmp_path) | {"NCI_SIP_LOG_LEVEL": "not-a-level"})
        assert launched[0][1].poll() is not None
    assert (tmp_path / "server.log").read_text()


def test_a_server_not_ready_in_time_is_reaped_and_reported(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch)
    with owned(tmp_path, ready_seconds=0) as server:
        with pytest.raises(TimeoutError, match=f"did not become ready; see {tmp_path}/server.log"):
            server.start(settings(tmp_path))
        assert launched[0][1].poll() is not None


def test_owned_health_bounds_the_http_read_and_treats_timeout_as_not_ready(monkeypatch):
    read_budgets: list[float | None] = []

    def stall(request: httpx2.Request) -> httpx2.Response:
        read_budgets.append(request.extensions["timeout"]["read"])
        raise httpx2.ReadTimeout("no response headers", request=request)

    def get(url: str, *, timeout: float | None, trust_env: bool) -> httpx2.Response:
        with httpx2.Client(
            transport=httpx2.MockTransport(stall), timeout=timeout, trust_env=trust_env
        ) as client:
            return client.get(url)

    monkeypatch.setattr(httpx2, "get", get)
    assert not _owned_health(8000, 0.125)
    assert read_budgets == [0.125]


def test_health_can_succeed_in_the_last_fraction_of_the_startup_budget(tmp_path, monkeypatch):
    process = Mock(spec=subprocess.Popen)
    process.poll.side_effect = [None, 0]
    monkeypatch.setattr(
        "nci_sip_acceptance.client.subprocess.Popen", lambda *_args, **_kwargs: process
    )
    clock = iter((0.0, 0.875))
    monkeypatch.setattr("nci_sip_acceptance.client.time", SimpleNamespace(monotonic=clock.__next__))
    attempts = []

    def healthy(port, timeout):
        attempts.append((port, timeout))
        return True

    monkeypatch.setattr("nci_sip_acceptance.client._owned_health", healthy)
    with owned(tmp_path, ready_seconds=1) as server:
        try:
            server.start(settings(tmp_path))
        except TimeoutError as error:
            pytest.fail(f"Readiness refused with a positive time budget: {error}")
        assert attempts == [(server.port, 0.125)]


def test_an_ambient_http_proxy_does_not_intercept_local_readiness(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch, SERVES_HEALTH)
    for key in os.environ.copy():
        if key.lower().endswith("_proxy"):
            monkeypatch.delenv(key)
    with socket.socket() as proxy, owned(tmp_path) as server:
        # A retained non-listening endpoint refuses proxy connections without a port race.
        proxy.bind(("127.0.0.1", 0))
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.getsockname()[1]}")
        try:
            server.start(settings(tmp_path))
        except TimeoutError as error:
            pytest.fail(f"Health did not reach the local child with an ambient proxy: {error}")
        assert health(server.port) == {"status": "ok"}
    assert launched[0][1].poll() is not None


def test_stop_kills_a_server_that_ignores_termination(tmp_path, monkeypatch):
    # sitecustomize runs in the child before the server: it records the child's pid and makes
    # SIGTERM stick, even against the server's own handler installation.
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import os, signal\n"
        f"open({str(tmp_path / 'child.pid')!r}, 'w').write(str(os.getpid()))\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "signal.signal = lambda *_arguments: None\n"
    )
    wait = subprocess.Popen.wait
    term_waits = []

    def expire_term_grace(process, timeout=None):
        if process.pid == pid and not term_waits:
            term_waits.append((timeout, process.poll()))
            raise subprocess.TimeoutExpired(process.args, timeout)
        return wait(process, timeout=timeout)

    environment = server_environment("fixture", tmp_path / "data", UPSTREAM) | {
        "PYTHONPATH": str(hooks)
    }
    server = OwnedServer(
        environment, tmp_path / "server.log", data_dir=tmp_path / "data", require_index=False
    )
    with server:
        server.start(settings(tmp_path))
        pid = int((tmp_path / "child.pid").read_text())
        with monkeypatch.context() as grace:
            grace.setattr(subprocess.Popen, "wait", expire_term_grace)
            server.stop()
    assert term_waits == [(STOP_SECONDS, None)]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_a_second_start_is_refused_and_the_first_server_stays_owned(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch)
    with owned(tmp_path) as server:
        server.start(settings(tmp_path))
        with pytest.raises(RuntimeError, match="already running"):
            server.start(settings(tmp_path))
        assert health(server.port) == {"status": "ok"}
    assert launched[0][1].poll() is not None


def stand_in_children(monkeypatch, script=None):
    """Record real children, optionally replacing the CLI by an owned test program."""
    spawn = subprocess.Popen
    launched = []

    def launch(command, **options):
        process = spawn([sys.executable, "-c", script] if script else command, **options)
        launched.append((options["env"], process))
        return process

    monkeypatch.setattr("nci_sip_acceptance.client.subprocess.Popen", launch)
    return launched


@pytest.mark.parametrize("required", [False, True])
def test_the_child_is_told_whether_an_index_is_required(tmp_path, monkeypatch, required):
    launched = stand_in_children(monkeypatch, SERVES_HEALTH)
    server = OwnedServer(
        {}, tmp_path / "server.log", data_dir=tmp_path / "data", require_index=required
    )
    with server:
        server.start({})
    assert launched[0][0].get("NCI_SIP_HTTP_REQUIRE_INDEX") == ("1" if required else "0")


def test_an_ambient_server_setting_does_not_reach_the_child(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch, SERVES_HEALTH)
    ambient = {"PATH": "/bin", "NCI_SIP_LOG_LEVEL": "ambient"}
    with OwnedServer(
        ambient, tmp_path / "server.log", data_dir=tmp_path / "data", require_index=False
    ) as server:
        server.start({})
    assert "NCI_SIP_LOG_LEVEL" not in launched[0][0]
    assert launched[0][0]["PATH"] == "/bin"


def test_a_failed_start_outside_a_scope_still_reaps_the_child(tmp_path, monkeypatch):
    launched = stand_in_children(monkeypatch, WAITS_FOR_SIGNAL)
    server = OwnedServer(
        {},
        tmp_path / "server.log",
        data_dir=tmp_path / "data",
        require_index=False,
        ready_seconds=0,
    )
    with pytest.raises(TimeoutError):
        server.start({})
    assert launched[0][1].poll() is not None


def test_a_health_refusal_is_reported_and_the_child_is_reaped(tmp_path, monkeypatch):
    """A reachable listener does not make an HTTP refusal a successful startup."""
    script = SERVES_HEALTH.replace("self.send_response(200)", "self.send_response(503)")
    launched = stand_in_children(monkeypatch, script)
    with owned(tmp_path) as server:
        with pytest.raises(RuntimeError, match="health endpoint returned HTTP 503"):
            server.start({})
        assert launched[0][1].poll() is not None


def test_the_advertised_endpoint_is_owned_before_the_child_starts(tmp_path):
    """Given the advertised URL, another process cannot claim its address before start."""
    with owned(tmp_path) as server, socket.socket() as contender:
        contender.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError) as failure:
            contender.bind(("127.0.0.1", server.port))
        assert failure.value.errno == errno.EADDRINUSE


def test_final_stop_cannot_start_another_child_on_a_released_endpoint(tmp_path):
    """Final stop ends ownership; restarting requires a fresh OwnedServer."""
    with owned(tmp_path) as server:
        server.start(settings(tmp_path))
        server.stop()
        with pytest.raises(RuntimeError, match="stopped"):
            server.start(settings(tmp_path))
