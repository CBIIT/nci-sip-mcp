"""An adapter setup error reports the first startup failure without dumping the child log."""

import errno
import json
import re
import shlex
import shutil
import socket
import sys

import pytest

from conftest import STAND_IN, SUITE, unreachable_port

pytest_plugins = ["pytester"]

NODE = (
    "tests/test_permissions.py::test_public_probes_reveal_only_status_and_reject_an_untrusted_host"
)
ADAPTER = SUITE.parents[1] / "scripts" / "permissions_fixture.py"
MAX_PORT = 65535
EARLY_EXIT = 17


def _setup_failure(suite, monkeypatch, *command):
    shutil.copyfile(SUITE / "test_permissions.py", suite.path / "tests/test_permissions.py")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_SECURITY_SERVER", shlex.join(command))
    result = suite.runpytest_subprocess(NODE, "-p", STAND_IN, "-p", "no:cacheprovider", timeout=60)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.assert_outcomes(errors=1)
    output = result.stdout.str() + result.stderr.str()
    assert "PRIVATE-STARTUP-CANARY" not in output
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
            )
        evidence = _setup_failure(compliant, monkeypatch, sys.executable, str(ADAPTER))
    assert evidence["reason"] == "process-exited"
    assert evidence["assigned_port"] == port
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


def test_a_stalled_health_response_is_reported_at_the_startup_deadline(compliant, monkeypatch):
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
        evidence = _setup_failure(compliant, monkeypatch, sys.executable, str(adapter))
    assert evidence["reason"] == "deadline"
    assert evidence["exit_code"] is None
    assert evidence["assigned_port"] == port
    assert evidence["first_probe"] == evidence["last_probe"]
    assert evidence["last_probe"]["status"] == "ReadTimeout"
    assert evidence["launch_ns"] <= evidence["last_probe"]["ns"] <= evidence["failure_ns"]
