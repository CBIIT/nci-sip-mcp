"""A remote server under test: the harness connects to a streamable-HTTP endpoint, announces what
the operator sets on the server, probes it before the first test, and gets the state a test needs
from the operator's state-change hook.

The server is the compliant server over streamable HTTP (`COMPLIANT_SERVER_TRANSPORT=http`),
started for each test (a hook that restarts it, restart_stub.py, starts it and restarts it with
a scenario's settings). A child-bound fixture URL must not outlive the test that owns it.
"""

import errno
import json
import os
import runpy
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import anyio
import httpx2
import pytest
from restart_stub import running_stub

from conftest import LICENCE_KEY, STAND_IN, unreachable_port
from nci_sip_acceptance import client, environments
from nci_sip_acceptance import remote as remote_module
from nci_sip_acceptance.client import Target, open_remote_session, wait_for_endpoint
from nci_sip_acceptance.fixture_server import FixtureServer, FixtureSet
from nci_sip_acceptance.owned_process import stop_child
from nci_sip_acceptance.remote import StateHook, announcement, probe
from nci_sip_acceptance.tools import Process

pytest_plugins = ["pytester"]

RESTART_STUB = Path(__file__).parent / "restart_stub.py"
CREDENTIAL = "Bearer selftest-credential"
PROTOCOL = "tests/test_protocol.py::"
TOOLS_LIST = f"{PROTOCOL}test_tools_list_names_the_tools_of_the_profile_and_no_other"
OWN_SERVER = f"{PROTOCOL}test_a_correlation_identifier_goes_upstream_and_comes_back"
PREPARED = f"{PROTOCOL}test_the_index_manifest_states_what_the_index_holds[index_manifest]"
UNKNOWN_RELEASE = (
    "tests/test_crosscutting.py::test_a_release_the_platform_does_not_serve_fails_closed"
    "[get_concept]"
)
LICENCE_REACHES = (
    "tests/test_crosscutting.py::"
    "test_the_licence_key_reaches_the_platform_and_nothing_the_server_returns_or_logs"
)
# A test that fails with the credential in its message, as a server that echoed it back would.
USAGE_ERROR = 4
# TCP endpoints use a nonzero unsigned 16-bit port.
MAX_TCP_PORT = 65535
ECHO = """
import os
import pytest

pytestmark = pytest.mark.gate

def test_echo(tools):
    assert "echoed" == os.environ["NCI_SIP_ACCEPTANCE_AUTHORIZATION"]


def test_echo_token(tools):
    assert "echoed" == os.environ["NCI_SIP_ACCEPTANCE_AUTHORIZATION"].partition(" ")[2]
"""


# Only the copied-suite self-test plugin adopts this explicitly passed descriptor.
INHERITED_FIXTURE = """
import os
import socket
from nci_sip_acceptance import fixture_server

_listener = socket.socket(fileno=int(os.environ["SELFTEST_FIXTURE_FD"]))
_listener.set_inheritable(False)
_original_fixture_server = fixture_server.FixtureServer

class InheritedFixtureServer(_original_fixture_server):
    def __init__(self, fixtures, address=("127.0.0.1", 0)):
        listener = _listener if address == _listener.getsockname() else None
        super().__init__(fixtures, address, listener=listener)

fixture_server.FixtureServer = InheritedFixtureServer
"""


@dataclass(frozen=True)
class Stub:
    """The compliant server over HTTP, with what it and its restart command are given."""

    url: str
    fixture_port: int
    environment: dict[str, str]
    credentials: Path
    record: Path
    fixture_listener: socket.socket | None = None


@contextmanager
def fixture_target(unreachable: bool) -> Iterator[tuple[int, socket.socket | None]]:
    if unreachable:
        with unreachable_port() as port:
            yield port, None
    else:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            yield listener.getsockname()[1], listener


@pytest.fixture
def stub(tmp_path_factory, request):
    """The compliant server, running over HTTP on a port of its own, which reaches a fixture
    server at `fixture_port`, answers 401 to a request without the credential and keeps the
    credential each request brought. The unreachable variant reserves its fixture target
    without listening; other tests start a real fixture listener there."""

    directory = tmp_path_factory.mktemp("stub")
    with fixture_target(getattr(request, "param", None) == "unreachable") as (
        fixture_port,
        fixture_listener,
    ):
        environment = {
            "NCI_SIP_EVS_BASE_URL": f"http://127.0.0.1:{fixture_port}/evs",
            "COMPLIANT_SERVER_PORT": "0",
            "COMPLIANT_SERVER_AUTHORIZATION": CREDENTIAL,
            "COMPLIANT_SERVER_AUTH_LOG": str(directory / "credentials.log"),
            "COMPLIANT_SERVER_PROFILE": "evs",
            "COMPLIANT_SERVER_NO_CACHE": "1",
            "RESTART_PID_FILE": str(directory / "server.pid"),
            "RESTART_RECORD": str(directory / "restarts.log"),
        }
        with running_stub(environment) as endpoint:
            assert endpoint["event"] == "compliant_server_bound"
            assert endpoint["host"] == "127.0.0.1"
            port = endpoint["port"]
            assert isinstance(port, int) and 1 <= port <= MAX_TCP_PORT
            environment["COMPLIANT_SERVER_PORT"] = str(port)
            started = Stub(
                f"http://127.0.0.1:{port}/mcp",
                fixture_port,
                environment,
                directory / "credentials.log",
                directory / "restarts.log",
                fixture_listener,
            )
            assert wait_for_endpoint(started.url, CREDENTIAL, 60) is None
            yield started


@pytest.fixture
def hook_interpreter(request, tmp_path):
    if not getattr(request, "param", False):
        return sys.executable
    interpreter = tmp_path / "python with spaces"
    interpreter.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    interpreter.chmod(0o700)
    return str(interpreter)


@pytest.fixture
def restart_command(hook_interpreter):
    return shlex.join([hook_interpreter, str(RESTART_STUB)])


@pytest.fixture
def remote(compliant, monkeypatch, stub, restart_command):
    """The suite's tests, run against the remote server: `run(*arguments)` gives the result of
    the run and its report."""

    monkeypatch.delenv("NCI_SIP_ACCEPTANCE_SERVER")
    monkeypatch.delenv("NCI_SIP_ACCEPTANCE_PREPARE")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_URL", stub.url)
    # Unbuffered output reaches the captured file descriptor at once; a harness line written
    # while the test's output is captured is then lost, so the run proves it is shown anyway.
    monkeypatch.setenv("PYTHONUNBUFFERED", "1")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_AUTHORIZATION", CREDENTIAL)
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_FIXTURE_BIND", f"127.0.0.1:{stub.fixture_port}")
    # What the operator's restart command is given by the environment it runs in.
    for name, value in stub.environment.items():
        monkeypatch.setenv(name, value)
    (compliant.path / "tests" / "test_echo.py").write_text(ECHO, encoding="utf-8")
    if stub.fixture_listener is not None:
        plugin = compliant.path / f"{STAND_IN}.py"
        plugin.write_text(plugin.read_text() + INHERITED_FIXTURE, encoding="utf-8")
        monkeypatch.setenv("SELFTEST_FIXTURE_FD", str(stub.fixture_listener.fileno()))
        popen = compliant.popen

        def inherited_popen(*arguments, **options):
            return popen(*arguments, **options, pass_fds=(stub.fixture_listener.fileno(),))

        monkeypatch.setattr(compliant, "popen", inherited_popen)

    def run(*arguments):
        # Our real restart hook gives the stub the child's bound URL; synthetic hooks do not.
        if os.environ.get("NCI_SIP_ACCEPTANCE_STATE_HOOK") == restart_command:
            monkeypatch.setenv("NCI_SIP_ACCEPTANCE_FIXTURE_BIND", "127.0.0.1:0")
        report = compliant.path / "report.json"
        result = compliant.runpytest_subprocess(
            *arguments, "-p", "no:cacheprovider", "-p", STAND_IN, f"--report={report}", "-rs"
        )
        found = json.loads(report.read_text(encoding="utf-8")) if report.exists() else None
        return result, found

    return run


@pytest.fixture
def separate_fixture(request: pytest.FixtureRequest, stub: Stub) -> Iterator[FixtureServer]:
    """A real fixture listener distinct from the unreachable stub target."""
    with FixtureServer(FixtureSet({}, {})) as upstream:
        request.node.add_report_section(
            "call",
            "endpoints",
            json.dumps(
                {"elsewhere": upstream.url, "fixture_port": stub.fixture_port, "listener": stub.url}
            ),
        )
        yield upstream


def outcomes_of(report):
    return {nodeid.partition("::")[2]: test["outcome"] for nodeid, test in report["tests"].items()}


def competing_bind(port):
    """Observe actual ownership at a child-launch boundary, without keeping the contender."""
    with socket.socket() as contender:
        contender.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            contender.bind(("127.0.0.1", port))
        except OSError as error:
            return error.errno
    return None


def test_restart_never_releases_the_advertised_http_listener(stub, monkeypatch):
    """Given a fixed URL, when its child is replaced, another process cannot claim it."""
    restart = runpy.run_path(str(RESTART_STUB))
    spawn = subprocess.Popen
    children, observed = [], []

    def launch(*arguments, **options):
        observed.append(competing_bind(int(stub.url.rsplit(":", 1)[1].split("/")[0])))
        child = spawn(*arguments, **options)
        children.append(child)
        return child

    for name, value in stub.environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(subprocess, "Popen", launch)
    try:
        restart["main"]()
        assert observed == [errno.EADDRINUSE]
    finally:
        for child in children:
            stop_child(child, seconds=10)


def test_no_hook_fixture_target_is_owned_before_the_harness_child_starts(remote, stub, monkeypatch):
    """Given a fixed upstream target, starting the harness leaves no claimable port window."""
    spawn = subprocess.Popen
    observed = []

    def launch(*arguments, **options):
        observed.append(competing_bind(stub.fixture_port))
        return spawn(*arguments, **options)

    monkeypatch.setattr(subprocess, "Popen", launch)
    result, report = remote(TOOLS_LIST)

    assert observed == [errno.EADDRINUSE]
    assert result.ret == 0
    assert outcomes_of(report) == {TOOLS_LIST.partition("::")[2]: "passed"}


def test_initial_stub_answers_authenticated_mcp_on_its_owned_endpoint(stub):
    with open_remote_session(stub.url, CREDENTIAL) as session:
        assert "get_concept" in {tool.name for tool in session.list_tools().tools}


def test_parent_reaps_each_replaced_child_and_the_final_child(tmp_path, monkeypatch):
    """Given an owned endpoint, restart and final teardown leave no unreaped child."""
    environment = {
        "NCI_SIP_EVS_BASE_URL": "http://127.0.0.1:1/evs",
        "RESTART_PID_FILE": str(tmp_path / "server.pid"),
    }
    spawn, children = subprocess.Popen, []

    def launch(*arguments, **options):
        child = spawn(*arguments, **options)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    restart = runpy.run_path(str(RESTART_STUB))
    try:
        with running_stub(environment):
            for name, value in environment.items():
                monkeypatch.setenv(name, value)
            restart["main"]()
            assert children[0].returncode is not None
            assert children[0].pid != children[1].pid
        assert children[1].returncode is not None
        assert not Path(environment["RESTART_PID_FILE"]).exists()
    finally:
        for child in children:
            stop_child(child, seconds=10)


def test_failed_initial_start_removes_its_process_record(tmp_path):
    pid_file = tmp_path / "server.pid"
    environment = os.environ | {
        "RESTART_PID_FILE": str(pid_file),
        "COMPLIANT_SERVER_PORT": "0",
    }
    # The child exits during configuration, before it can announce or serve an endpoint.
    environment.pop("NCI_SIP_EVS_BASE_URL", None)
    environment.pop("RESTART_RECORD", None)
    with (
        pytest.raises(RuntimeError, match="exited before announcing its endpoint"),
        running_stub(environment),
    ):
        pytest.fail("The invalid child must not start")

    assert not pid_file.exists()


def test_announced_endpoint_refuses_another_reuse_address_bind(monkeypatch, capsys):
    monkeypatch.setenv("NCI_SIP_EVS_BASE_URL", "http://127.0.0.1:1/evs")
    monkeypatch.setenv("COMPLIANT_SERVER_TRANSPORT", "http")
    monkeypatch.setenv("COMPLIANT_SERVER_PORT", "0")
    server = runpy.run_path(str(RESTART_STUB.with_name("compliant_server.py")))
    binding_errors = []

    async def inspect_announced_endpoint(_server, **_options):
        # Observe the published address before uvicorn can turn a bare bind into a listener.
        endpoint = json.loads(capsys.readouterr().out)
        with socket.socket() as contender:
            contender.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                contender.bind((endpoint["host"], endpoint["port"]))
            except OSError as error:
                binding_errors.append(error.errno)

    monkeypatch.setattr("uvicorn.Server.serve", inspect_announced_endpoint)
    anyio.run(server["main"])

    assert binding_errors == [errno.EADDRINUSE]


def test_a_remote_server_is_tested_over_streamable_http_with_the_credential_on_every_request(
    remote, stub
):
    _, report = remote(TOOLS_LIST, "tests/test_echo.py")

    assert report["transport"] == "streamable-http"
    assert outcomes_of(report)[TOOLS_LIST.partition("::")[2]] == "passed"
    sent = stub.credentials.read_text(encoding="utf-8").splitlines()
    assert sent
    assert set(sent) == {CREDENTIAL}


def test_stateful_remote_calls_establish_and_reuse_an_http_session(stub, monkeypatch):
    exchanges = []
    note_refusal = client._note_refusal

    async def record(statuses, response):
        exchanges.append(
            (response.request.headers.get("Mcp-Session-Id"), response.headers.get("Mcp-Session-Id"))
        )
        await note_refusal(statuses, response)

    monkeypatch.setattr(client, "_note_refusal", record)
    with open_remote_session(stub.url, CREDENTIAL, timeout=30, stateful=True) as session:
        arguments = {"terminology": "ncit", "code": "invalid", "release": "26.09d"}
        first = session.call_tool("get_concept", arguments)
        second = session.call_tool("get_concept", arguments)
    replies = (first, second)
    assert all(reply.is_error for reply in replies)
    assert first.structured_content["error"]["code"] == "invalid_request"
    issued = {received for _, received in exchanges if received}
    assert len(issued) == 1
    assert sum(sent in issued for sent, _ in exchanges) >= len(replies)


def test_the_credential_appears_in_no_output_of_the_harness(remote):
    result, report = remote("tests/test_echo.py")

    assert outcomes_of(report) == {"test_echo": "failed", "test_echo_token": "failed"}
    written = result.stdout.str() + result.stderr.str() + json.dumps(report)
    assert CREDENTIAL.partition(" ")[2] not in written  # neither the value nor its token
    assert "[authorization withheld]" in result.stdout.str()


def test_the_harness_tells_the_operator_what_to_set_on_the_server(remote, stub):
    result, _ = remote(TOOLS_LIST)

    assert result.ret == 0
    result.stdout.fnmatch_lines(
        [
            "settings of the server under test:",
            "*NCI_SIP_UPSTREAM_MODE=fixture",
            f"*NCI_SIP_EVS_BASE_URL=http://127.0.0.1:{stub.fixture_port}/evs",
        ]
    )


def test_without_a_restart_command_the_tests_that_need_a_server_of_their_own_are_not_run(remote):
    result, report = remote(TOOLS_LIST, UNKNOWN_RELEASE, OWN_SERVER)

    result.stdout.fnmatch_lines(
        ["SKIPPED * needs a server of its own (NCI_SIP_ACCEPTANCE_STATE_HOOK)"]
    )
    assert outcomes_of(report) == {
        TOOLS_LIST.partition("::")[2]: "passed",
        UNKNOWN_RELEASE.partition("::")[2]: "skipped",
        OWN_SERVER.partition("::")[2]: "skipped",
    }
    # A tool whose only tests did not run is not accepted: its row reads NOT RUN.
    assert report["tools"]["get_concept"]["outcome"] == "NOT RUN"
    assert report["tools"]["get_concept"]["counts"] == {"skipped": 1}


def test_a_test_that_needs_the_index_is_not_run_until_the_operator_declares_it_prepared(remote):
    result, report = remote(PREPARED)

    result.stdout.fnmatch_lines(
        ["SKIPPED * NOT RUN: the server is not declared prepared (NCI_SIP_ACCEPTANCE_PREPARED)"]
    )
    assert outcomes_of(report) == {PREPARED.partition("::")[2]: "skipped"}


@pytest.mark.parametrize("hook_interpreter", [True], ids=["spaced-python"], indirect=True)
def test_the_state_hook_gives_scenario_and_own_server_tests_a_server_of_their_own(
    remote, stub, monkeypatch, restart_command
):
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_STATE_HOOK", restart_command)
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_PREPARED", "1")
    chosen = (UNKNOWN_RELEASE, LICENCE_REACHES, OWN_SERVER, TOOLS_LIST, PREPARED)

    # Another local process can own a port selected before the fixture child starts.
    with unreachable_port() as occupied:
        monkeypatch.setenv("NCI_SIP_ACCEPTANCE_FIXTURE_BIND", f"127.0.0.1:{occupied}")
        result, report = remote(*chosen)

    assert result.ret == 0, result.stdout.str() + result.stderr.str()
    assert {test["outcome"] for test in report["tests"].values()} == {"passed"}
    assert len(report["tests"]) == len(chosen)
    # The server is restarted before the probe; the tests on it as the operator left it run
    # first, then the test that needs a server of its own, then each scenario set; and the server
    # is left as it was found. The licence key is the setting of the license/restricted
    # scenario, and the harness's credential is not given to the hook.
    seen = [json.loads(line) for line in stub.record.read_text(encoding="utf-8").splitlines()]
    assert [each["licenceKey"] for each in seen[1:]] == [None, None, LICENCE_KEY, None, None]
    assert {each["credentialGiven"] for each in seen} == {False}
    assert [each["scenarios"] for each in seen[1:]] == [
        "",
        "",
        "license/restricted",
        "release/unknown",
        "",
    ]


@pytest.mark.parametrize("stub", ["unreachable"], indirect=True)
def test_dependent_tests_fail_when_the_server_does_not_reach_the_fixture_server(
    remote, monkeypatch, stub
):
    with socket.socket() as contender, pytest.raises(OSError) as refused:
        contender.bind(("127.0.0.1", stub.fixture_port))
    assert refused.value.errno == errno.EADDRINUSE
    with socket.socket() as connection:
        connection.settimeout(0.2)
        assert connection.connect_ex(("127.0.0.1", stub.fixture_port)) != 0
    elsewhere = 0
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_FIXTURE_BIND", f"127.0.0.1:{elsewhere}")

    result, report = remote(TOOLS_LIST)

    assert result.ret == 1, {
        "elsewhere": elsewhere,
        "fixture_port": stub.fixture_port,
        "listener": result.stdout.str(),
    }
    result.stdout.fnmatch_lines(["*the server under test does not reach the fixture server*"])
    assert outcomes_of(report) == {TOOLS_LIST.partition("::")[2]: "failed"}


def test_every_dependent_test_fails_when_the_server_does_not_answer(remote, monkeypatch):
    with unreachable_port() as port:
        monkeypatch.setenv("NCI_SIP_ACCEPTANCE_URL", f"http://127.0.0.1:{port}/mcp")

        result, report = remote(TOOLS_LIST, "tests/test_echo.py")

    assert outcomes_of(report) == {
        TOOLS_LIST.partition("::")[2]: "failed",
        "test_echo": "failed",
        "test_echo_token": "failed",
    }
    assert result.ret == 1
    result.stdout.fnmatch_lines(["*the server under test does not answer (*"])


def test_selected_live_mode_refuses_a_remote_target_without_a_report(remote, monkeypatch):
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_MODE", "live")
    monkeypatch.setenv(environments.VARIABLE, "evs-only")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_PROFILE", "unified")
    for key in list(os.environ):
        if environments.external_runtime_setting(key) or key in {
            *client.UPSTREAM_VARIABLES,
            *environments.CREDENTIAL_SURFACES,
            "NCI_SIP_ACCEPTANCE_FIXTURE_BIND",
        }:
            monkeypatch.delenv(key)
    result, report = remote(TOOLS_LIST)
    assert result.ret == USAGE_ERROR
    assert report is None
    assert result.stderr.str().strip() == (
        "ERROR: NCI_SIP_ACCEPTANCE_URL is incompatible with the selected live environment"
    )


def test_naming_a_command_and_an_endpoint_stops_the_run_with_a_usage_error(compliant, monkeypatch):
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_URL", "http://127.0.0.1:9/mcp")

    result = compliant.runpytest_subprocess("tests", "-p", "no:cacheprovider", "-p", STAND_IN)

    assert result.ret == USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*NCI_SIP_ACCEPTANCE_URL and NCI_SIP_ACCEPTANCE_SERVER are both set; name one server*"]
    )


def fetches_at_startup(path, *, interpreter=None):
    """A state hook whose server asks the fixture server something while it starts."""

    code = f"""import os, urllib.error, urllib.request
try:
    with urllib.request.urlopen(os.environ['NCI_SIP_EVS_BASE_URL'] + '{path}'):
        pass
except urllib.error.HTTPError as error:
    with error:
        raise
"""
    return shlex.join([interpreter or sys.executable, "-c", code]) + " || true"


@pytest.mark.parametrize("stub", ["unreachable"], indirect=True)
def test_a_server_that_asks_the_fixture_server_while_the_hook_starts_it_passes_the_probe(
    remote, monkeypatch
):
    # The compliant server keeps asking the fixture server it was given, not this one.
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_FIXTURE_BIND", "127.0.0.1:0")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_STATE_HOOK", fetches_at_startup("/api/v1/version"))

    result, report = remote(TOOLS_LIST)

    assert result.ret == 0
    assert outcomes_of(report) == {TOOLS_LIST.partition("::")[2]: "passed"}


@pytest.mark.parametrize("hook_interpreter", [True], ids=["spaced-python"], indirect=True)
def test_requests_without_a_fixture_while_the_hook_starts_the_server_fail_dependent_tests(
    remote, monkeypatch, hook_interpreter
):
    monkeypatch.setenv(
        "NCI_SIP_ACCEPTANCE_STATE_HOOK",
        fetches_at_startup("/api/v1/nothing", interpreter=hook_interpreter),
    )

    result, report = remote(TOOLS_LIST, "tests/test_echo.py")

    assert outcomes_of(report) == {
        TOOLS_LIST.partition("::")[2]: "no_fixture",
        "test_echo": "no_fixture",
        "test_echo_token": "no_fixture",
    }
    assert all(
        test["unmatched"] == ["GET evs /api/v1/nothing {}"] for test in report["tests"].values()
    )
    assert result.ret == 1
    result.stdout.fnmatch_lines(
        ["*upstream requests without a fixture while the server started:*", "*/api/v1/nothing*"]
    )


def test_unmatched_requests_during_a_state_change_are_reported_for_its_test(remote, monkeypatch):
    fetch = fetches_at_startup("/api/v1/nothing")
    command = f'if [ -n "$NCI_SIP_ACCEPTANCE_SCENARIOS" ]; then {fetch}; fi'
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_STATE_HOOK", command)

    result, report = remote(TOOLS_LIST, UNKNOWN_RELEASE)

    assert outcomes_of(report) == {
        TOOLS_LIST.partition("::")[2]: "passed",
        UNKNOWN_RELEASE.partition("::")[2]: "no_fixture",
    }
    assert report["tests"][UNKNOWN_RELEASE]["unmatched"] == ["GET evs /api/v1/nothing {}"]
    assert result.ret == 1


def test_a_failed_scenario_state_change_is_reported_for_its_test(remote, monkeypatch):
    command = 'if [ -n "$NCI_SIP_ACCEPTANCE_SCENARIOS" ]; then echo "state unavailable"; exit 3; fi'
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_STATE_HOOK", command)

    result, report = remote(TOOLS_LIST, UNKNOWN_RELEASE)

    assert outcomes_of(report) == {
        TOOLS_LIST.partition("::")[2]: "passed",
        UNKNOWN_RELEASE.partition("::")[2]: "failed",
    }
    assert result.ret == 1
    result.stdout.fnmatch_lines(["*state unavailable*"])


def test_a_remote_server_is_tested_by_one_process(remote):
    result, _ = remote("-n", "2", TOOLS_LIST)

    assert result.ret == USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*a remote server (NCI_SIP_ACCEPTANCE_URL) is tested by one process*"]
    )


# ---- the state hook, called directly


@contextmanager
def hook_for(stub, tmp_path, command, timeout=30, authorization=CREDENTIAL):
    target = Target(
        "fixture",
        [],
        "evs",
        url=stub.url,
        authorization=authorization,
        state_hook=command,
        state_hook_timeout=timeout,
    )
    with FixtureServer(FixtureSet({}, {})) as upstream:
        yield StateHook(target, upstream, tmp_path / "output.log")


def test_a_scenario_set_gets_one_state_change_and_a_server_of_its_own_every_time(stub, tmp_path):
    runs = tmp_path / "runs.txt"
    with hook_for(stub, tmp_path, f'echo "$SETTING" >> {runs}') as hook:
        hook.apply(("a/one",), {"SETTING": "one"})
        hook.apply(("a/one",), {"SETTING": "one"})
        hook.apply((), {"SETTING": "own"}, fresh=True)
        hook.apply((), {"SETTING": "own"}, fresh=True)
        hook.apply(("a/two",), {"SETTING": "two"})
        hook.restore()
        hook.restore()

    assert runs.read_text(encoding="utf-8").splitlines() == ["one", "own", "own", "two", ""]


def test_the_hook_gets_the_fixture_and_scenario_settings_but_none_of_the_developers_own(
    stub, tmp_path, monkeypatch
):
    seen = tmp_path / "environment.txt"
    monkeypatch.setenv("NCI_SIP_EVS_LICENSE_KEY", "developers-own-key")
    monkeypatch.setenv("NCI_SIP_UPSTREAM_MODE", "live")
    monkeypatch.setenv("NCI_SIP_DATA_DIR", "/developers/data")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_PREPARED", "1")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_AUTHORIZATION", CREDENTIAL)
    with hook_for(stub, tmp_path, f"env > {seen}") as hook:
        hook.apply(("a/one", "a/two"), {"NCI_SIP_EVS_LICENSE_KEY": "the-scenarios"})

    given = dict(
        line.split("=", 1) for line in seen.read_text(encoding="utf-8").splitlines() if "=" in line
    )
    assert given["NCI_SIP_EVS_LICENSE_KEY"] == "the-scenarios"
    assert given["NCI_SIP_UPSTREAM_MODE"] == "fixture"
    assert given["NCI_SIP_EVS_BASE_URL"].endswith("/evs")
    assert given["NCI_SIP_ACCEPTANCE_SCENARIOS"] == "a/one,a/two"
    assert given["NCI_SIP_ACCEPTANCE_PREPARED"] == "1"
    assert "NCI_SIP_DATA_DIR" not in given
    assert "NCI_SIP_ACCEPTANCE_AUTHORIZATION" not in given


def test_a_state_hook_that_fails_fails_the_test_with_what_it_said_less_the_credential(
    stub, tmp_path, monkeypatch
):
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_AUTHORIZATION", CREDENTIAL)
    command = (
        f'printf "%s" "{"x" * 3000}"; '
        f'echo "told {CREDENTIAL}, has [$NCI_SIP_ACCEPTANCE_AUTHORIZATION]"; exit 3'
    )

    with pytest.raises(pytest.fail.Exception) as ended, hook_for(stub, tmp_path, command) as hook:
        hook.apply(("a/one",), {})

    said = ended.value.msg
    assert "failed with exit status 3" in said
    assert "told [authorization withheld], has []" in said


def test_a_state_hook_that_does_not_return_fails_the_test(stub, tmp_path):
    with (
        pytest.raises(pytest.fail.Exception, match="did not return within 0\\.3 s"),
        # A finite workload makes the test fail even if the hook timeout is removed.
        hook_for(stub, tmp_path, "sleep 5", timeout=0.3) as hook,
    ):
        hook.apply(("a/one",), {})


def test_a_server_that_does_not_come_back_fails_the_test(tmp_path):
    with unreachable_port() as port:
        gone = Stub(f"http://127.0.0.1:{port}/mcp", 0, {}, tmp_path, tmp_path)

        with (
            pytest.raises(
                pytest.fail.Exception, match="does not answer \\(nothing within 0\\.3 s\\)"
            ),
            hook_for(gone, tmp_path, "true", timeout=0.3) as hook,
        ):
            hook.apply(("a/one",), {})


def observe_remote_budgets(monkeypatch, requested_timeout):
    budgets, sdk_budgets, http_budgets = [], [], []
    actual_open, actual_sdk, actual_http = (
        client.open_remote_session,
        client.Client,
        client.create_mcp_http_client,
    )

    def safe(seconds):
        return (
            seconds
            if seconds is not None and 0 < seconds <= requested_timeout
            else requested_timeout
        )

    def observe_budget(url, authorization, *, timeout, statuses):
        budgets.append(timeout)
        return actual_open(url, authorization, timeout=safe(timeout), statuses=statuses)

    def sdk_client(*args, read_timeout_seconds, **kwargs):
        sdk_budgets.append(read_timeout_seconds)
        return actual_sdk(*args, read_timeout_seconds=safe(read_timeout_seconds), **kwargs)

    def http_client(*, timeout=None, **kwargs):
        bounds = None if timeout is None else timeout.as_dict()
        http_budgets.append(bounds)
        applied = httpx2.Timeout(requested_timeout)
        if bounds is not None and all(safe(value) == value for value in bounds.values()):
            applied = timeout
        return actual_http(timeout=applied, **kwargs)

    monkeypatch.setattr(client, "open_remote_session", observe_budget)
    monkeypatch.setattr(client, "Client", sdk_client)
    monkeypatch.setattr(client, "create_mcp_http_client", http_client)
    return budgets, sdk_budgets, http_budgets


def test_readiness_caps_the_last_retry_to_the_remaining_budget(monkeypatch):
    now = 0.0
    attempts: list[float] = []
    sleeps: list[float] = []

    def monotonic() -> float:
        return now

    def sleep(offered: float) -> None:
        nonlocal now
        sleeps.append(offered)
        now += max(0, offered)

    def unavailable(_url, _authorization, *, timeout: float, statuses):
        nonlocal now
        attempts.append(timeout)
        now += 0.125
        raise OSError("no reply")

    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=monotonic, sleep=sleep))
    monkeypatch.setattr(client, "open_remote_session", unavailable)

    assert wait_for_endpoint("http://unused.invalid/mcp", None, 1) == "nothing within 1 s"
    assert attempts == [1, 0.375]
    assert sleeps == [0.5, 0.25]


def test_the_configured_timeout_ends_the_wait_for_a_server_that_takes_the_connection_and_is_silent(
    tmp_path, monkeypatch
):
    requested_timeout = 1
    # Clamp only the test's actual connections; keep the raw offers for the assertions.
    budgets, sdk_budgets, http_budgets = observe_remote_budgets(monkeypatch, requested_timeout)
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        taking = Stub(f"http://127.0.0.1:{silent.getsockname()[1]}/mcp", 0, {}, tmp_path, tmp_path)

        with (
            pytest.raises(pytest.fail.Exception, match="nothing within 1 s\\) after the state"),
            hook_for(taking, tmp_path, "true", timeout=requested_timeout) as hook,
        ):
            hook.apply(("a/one",), {})

    assert budgets, "A silent connection did not exercise the configured transport budget"
    # Assert after the readiness loop, which treats exceptions as "not yet".
    assert all(0 < budget <= requested_timeout for budget in budgets)
    assert sdk_budgets == budgets
    assert http_budgets == [httpx2.Timeout(budget).as_dict() for budget in budgets]


def test_a_server_that_refuses_the_credential_fails_the_test_at_once_naming_the_status_only(
    stub, tmp_path, monkeypatch
):
    attempts = []
    actual_open = client.open_remote_session

    def open_once(url, *args, **kwargs):
        attempts.append(url)
        if len(attempts) > 1:
            pytest.fail("An authorization refusal must not open another session")
        return actual_open(url, *args, **kwargs)

    def refuse_backoff(_seconds):
        pytest.fail("An authorization refusal must not retry")

    monkeypatch.setattr(client, "open_remote_session", open_once)
    monkeypatch.setattr(
        client, "time", SimpleNamespace(monotonic=time.monotonic, sleep=refuse_backoff)
    )

    with (
        pytest.raises(pytest.fail.Exception) as ended,
        hook_for(stub, tmp_path, "true", timeout=30, authorization="Bearer wrong") as hook,
    ):
        hook.apply(("a/one",), {})

    assert attempts == [stub.url]
    assert ended.value.msg == (
        "the server under test does not answer (HTTP 401) after the state change"
    )


def test_a_session_with_a_server_that_refuses_the_credential_fails(stub):
    with pytest.raises(ExceptionGroup), open_remote_session(stub.url, "Bearer wrong"):
        pass


def test_a_remote_process_has_no_standard_error_or_data_directory_to_read():
    assert Process(None, None, ()).written() == ""


def test_the_fixture_server_listens_where_it_is_told(stub):
    with FixtureServer(FixtureSet({}, {}), listener=stub.fixture_listener) as server:
        assert server.url == f"http://127.0.0.1:{stub.fixture_port}"
    with FixtureServer(FixtureSet({}, {}), ("0.0.0.0", 0)) as anywhere:  # noqa: S104
        assert anywhere.url.startswith("http://127.0.0.1:")


# ---- the checks before the first test, called directly

PINNED = {"terminology": "ncit"}


def test_a_profile_without_release_discovery_can_pass_the_probe(monkeypatch):
    session = SimpleNamespace(
        list_tools=lambda: SimpleNamespace(tools=[SimpleNamespace(name="get_form")])
    )
    monkeypatch.setattr(
        remote_module, "open_remote_session", lambda *_args, **_kwargs: nullcontext(session)
    )
    with FixtureServer(FixtureSet({}, {})) as upstream:
        assert probe("http://server.example/mcp", None, upstream, PINNED) is None
        assert upstream.log() == []


@pytest.mark.parametrize("settings", [{"url": "http://server.example/mcp"}, {"state_hook": "true"}])
def test_a_state_hook_requires_both_a_remote_endpoint_and_a_command(tmp_path, settings):
    target = Target("fixture", [], **settings)

    with (
        FixtureServer(FixtureSet({}, {})) as upstream,
        pytest.raises(ValueError, match="needs a remote server and the operator's hook"),
    ):
        StateHook(target, upstream, tmp_path / "hook.log")


def test_the_operator_is_told_the_urls_the_server_reaches_the_fixture_server_by(stub):
    named = Target("fixture", [], url=stub.url, fixture_url="https://fixtures.example")
    unnamed = Target("fixture", [], url=stub.url)

    with FixtureServer(FixtureSet({}, {})) as upstream:
        told, default = announcement(named, upstream), announcement(unnamed, upstream)

    assert told[:3] == [
        "settings of the server under test:",
        "  NCI_SIP_UPSTREAM_MODE=fixture",
        "  NCI_SIP_EVS_BASE_URL=https://fixtures.example/evs",
    ]
    assert f"  NCI_SIP_EVS_BASE_URL={upstream.url}/evs" in default


def test_a_server_that_asks_the_fixture_server_passes_the_probe_and_leaves_its_log_clean(stub):
    with FixtureServer(FixtureSet({}, {}), listener=stub.fixture_listener) as upstream:
        probe(stub.url, CREDENTIAL, upstream, PINNED)

        assert upstream.log() == []


@pytest.mark.parametrize("stub", ["unreachable"], indirect=True)
def test_a_server_that_asks_nothing_of_the_fixture_server_fails_the_probe(stub, separate_fixture):
    with pytest.raises(pytest.fail.Exception, match="does not reach the fixture server"):
        probe(stub.url, CREDENTIAL, separate_fixture, PINNED)


def test_a_server_that_gives_no_answer_fails_the_probe_without_its_message(stub):
    with unreachable_port() as port, pytest.raises(pytest.fail.Exception) as ended:
        probe(f"http://127.0.0.1:{port}/mcp", CREDENTIAL, None, PINNED)

    assert ended.value.msg.startswith("the server under test does not answer (")
    assert CREDENTIAL not in ended.value.msg


def test_without_a_fixture_server_the_probe_asks_only_for_an_answer(stub):
    assert probe(stub.url, CREDENTIAL, None, PINNED) is None


def reached_directly(upstream):
    """The log entries of a request made to the fixture server, as a server that reaches it
    makes one (the fixture set is empty, so none finds a fixture)."""

    try:
        with urllib.request.urlopen(f"{upstream.url}/evs/api/v1/version"):  # noqa: S310
            pass
    except urllib.error.HTTPError as error:
        with error:
            pass
    return upstream.log()


@pytest.mark.parametrize("stub", ["unreachable"], indirect=True)
def test_a_request_to_the_fixture_server_before_the_probe_does_not_pass_it(stub, separate_fixture):
    assert reached_directly(separate_fixture)

    with pytest.raises(pytest.fail.Exception, match="does not reach the fixture server"):
        probe(stub.url, CREDENTIAL, separate_fixture, PINNED)


@pytest.mark.parametrize("stub", ["unreachable"], indirect=True)
def test_what_the_server_asked_while_it_started_counts_as_reaching_the_fixture_server(
    stub, separate_fixture
):
    probe(stub.url, CREDENTIAL, separate_fixture, PINNED, [{"fixture": "recorded/x.json"}])

    assert separate_fixture.log() == []


@pytest.mark.parametrize("stub", ["unreachable"], indirect=True)
def test_requests_without_a_fixture_while_the_server_started_fail_the_probe(stub):
    with FixtureServer(FixtureSet({}, {})) as upstream:
        startup = reached_directly(upstream)

        with pytest.raises(pytest.fail.Exception, match="without a fixture while the server star"):
            probe(stub.url, CREDENTIAL, upstream, PINNED, startup)


def test_a_server_that_refuses_the_credential_fails_the_probe_naming_only_the_status(stub):
    with pytest.raises(pytest.fail.Exception) as ended:
        probe(stub.url, "Bearer wrong", None, PINNED)

    assert ended.value.msg == "the server under test does not answer (HTTP 401)"


def test_the_operator_is_warned_when_the_fixture_server_listens_on_every_address(stub):
    anywhere = Target("fixture", [], url=stub.url, fixture_bind=("0.0.0.0", 8099))  # noqa: S104
    named = replace(anywhere, fixture_url="https://fixtures.example")
    local = replace(anywhere, fixture_bind=("127.0.0.1", 8099))

    with FixtureServer(FixtureSet({}, {})) as upstream:
        warned, told, quiet = (announcement(t, upstream) for t in (anywhere, named, local))

    assert [line for line in warned if line.startswith("warning:")] == [
        (
            "warning: the fixture server listens on every address but the URLs name "
            f"{upstream.url}; if the server under test runs elsewhere, set "
            "NCI_SIP_ACCEPTANCE_FIXTURE_URL"
        )
    ]
    assert not [line for line in told + quiet if line.startswith("warning:")]
