"""An adapter setup error reports the first startup failure without dumping the child log."""

import errno
import json
import re
import shlex
import shutil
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
