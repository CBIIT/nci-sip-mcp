"""Protocol live checks obey held surfaces and the release discovered through MCP."""

import json
import shlex
import sys
from pathlib import Path

import pytest

from conftest import REVIEWED_ORIGINS, STAND_IN, synthetic_live

pytest_plugins = ["pytester"]
RESOURCE = "test_a_resource_read_is_json_in_its_mime_type_and_matches_its_tool_s_answer"
MIXED = "test_tools_list_is_the_same_after_a_content_call"


@pytest.fixture
def protocol_live(compliant, monkeypatch):
    synthetic_live(compliant)
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_MODE", "live")
    monkeypatch.setenv("NCI_SIP_ACCEPTANCE_PROFILE", "unified")
    monkeypatch.delenv("NCI_SIP_ACCEPTANCE_PREPARE", raising=False)
    server = Path(__file__).with_name("live_content_server.py")
    monkeypatch.setenv(
        "NCI_SIP_ACCEPTANCE_SERVER",
        shlex.join([sys.executable, str(server), str(compliant.path / "replies.json")]),
    )
    return compliant


def run_protocol(suite, nodes, rows, *, cadsr=None):
    origins = REVIEWED_ORIGINS | {"cadsr": cadsr}
    conftest = suite.path / "tests/conftest.py"
    conftest.write_text(
        conftest.read_text()
        + "\nfrom nci_sip_acceptance.environments import Environment\n"
        + "from dataclasses import replace\n"
        + "_offline_configure = pytest_configure\n"
        + "def pytest_configure(config):\n"
        + "    _offline_configure(config)\n"
        + "    config.stash[TARGET] = replace(config.stash[TARGET], environment=Environment(\n"
        + f"        'simulation', {origins!r},"
        + " {}, '0' * 64))\n"
    )
    (suite.path / "replies.json").write_text(json.dumps(rows))
    result = suite.runpytest_subprocess(
        *(f"tests/test_protocol.py::{node}" for node in nodes),
        "-p",
        "no:cacheprovider",
        "-p",
        STAND_IN,
        "-rs",
        "--report=run.json",
    )
    report = json.loads((suite.path / "run.json").read_text())
    calls = [
        json.loads(line) for line in (suite.path / "replies.requests").read_text().splitlines()
    ]
    return result, report, calls


def reply(tool, arguments, result, **extra):
    return {"tool": tool, "description": tool, "arguments": arguments, "result": result, **extra}


def discovery():
    return reply(
        "resolve_release",
        {"terminology": "ncit", "channel": "monthly"},
        {"terminology": "ncit", "version": "26.11e"},
    )


@pytest.mark.parametrize("allowed", [False, True])
def test_resource_hold_is_reported_and_lifts_with_the_selected_origin(protocol_live, allowed):
    row = reply(
        "get_data_element",
        {"publicId": "2200604"},
        {"publicId": "2200604", "version": "1"},
        uri="cadsr://data-element/2200604",
    )
    result, report, calls = run_protocol(
        protocol_live,
        [f"{RESOURCE}[data_element-publicId]"],
        [discovery(), row],
        cadsr="https://cadsr.invalid" if allowed else None,
    )
    expected = "passed" if allowed else "skipped"
    assert [row["outcome"] for row in report["tests"].values()] == [expected]
    assert result.ret == 0
    if allowed:
        assert {call["method"] for call in calls} == {"tools/call", "resources/read"}
    else:
        assert calls == []
        reasons = [
            line.partition(": ")[2] for line in result.stdout.lines if line.startswith("SKIPPED [")
        ]
        expected_reason = (
            "NOT RUN: cadsr surface held by live policy; "
            "10 Dec 2026 caDSR staging spot checks passed over NIH VPN (#383)"
        )
        assert reasons == [expected_reason]
        assert len(report["unrun_gates"]) == 1


@pytest.mark.parametrize("allowed", [False, True])
def test_mixed_gate_calls_every_permitted_surface(protocol_live, allowed):
    rows = [
        discovery(),
        reply(
            "get_concept",
            {"terminology": "ncit", "release": "26.09d", "code": "C4817"},
            {"code": "C4817"},
        ),
        reply("get_data_element", {"publicId": "2200604"}, {"publicId": "2200604"}),
    ]
    result, report, calls = run_protocol(
        protocol_live,
        [MIXED],
        rows,
        cadsr="https://cadsr.invalid" if allowed else None,
    )
    assert result.ret == 0
    assert [row["outcome"] for row in report["tests"].values()] == ["passed"]
    assert [call["name"] for call in calls] == (
        ["get_concept", "get_data_element"] if allowed else ["get_concept"]
    )


def test_release_resource_uses_current_content_pin(protocol_live):
    release = {"terminology": "ncit", "version": "26.11e"}
    rows = [
        discovery(),
        reply("resolve_release", {"terminology": "ncit"}, release, uri="ncit://release/26.11e"),
    ]
    result, report, calls = run_protocol(protocol_live, [f"{RESOURCE}[release]"], rows)
    assert result.ret == 0
    assert [row["outcome"] for row in report["tests"].values()] == ["passed"]
    assert [call["uri"] for call in calls if call["method"] == "resources/read"] == [
        "ncit://release/26.11e"
    ]
