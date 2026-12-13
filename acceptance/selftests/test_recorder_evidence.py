"""The real recorder self-tests retain useful failures without retaining private data."""

import json
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from recorder_evidence import observe_recorder
from recorder_evidence_controls import (
    PRIVATE_REPLY_FIXTURE_FAILURE,
    RELATION,
    RELATION_MODES,
    SENTINELS,
    STDERR_MODES,
    UTF8,
    UTF8_MODES,
)

pytest_plugins = ["pytester"]
PREFIX = "AssertionError: Recorder evidence: "


def _copy_recorder_cases(directory):
    here = Path(__file__).parent
    for name in (
        "test_record_selection.py",
        "http_receiver.py",
        "recorder_evidence.py",
        "recorder_evidence_controls.py",
    ):
        (directory / name).write_bytes((here / name).read_bytes())
    (directory / "pyproject.toml").write_bytes((here.parent / "pyproject.toml").read_bytes())


def _expected(mode, name):
    if mode in STDERR_MODES:
        return {
            "contacts": 1,
            "requests": 1,
            "first_refusal": "unavailable",
            "cli_reason": "unavailable",
        }
    count = 1 if name == UTF8 else 3
    reason, site = (
        ("accounting", "_fresh")
        if name == UTF8 or mode == "stale_during_read"
        else ("transport", "read")
    )
    first = {"reason": reason, "raised_in": site}
    return {
        "contacts": count,
        "requests": count,
        "first_refusal": "unavailable" if mode == "unavailable" else first,
        "cli_reason": "closed" if mode == "later" else reason,
    }


def _record(case):
    failure = case.find("failure")
    assert failure is not None, "expected the recorder assertion to fail"
    message = failure.get("message", "")
    if not message.startswith(PREFIX):
        pytest.fail("recorder failure evidence missing from JUnit")
    line, *context = message.removeprefix(PREFIX).splitlines()
    # Ignore pytest's own assertion explanation, not extra recorder diagnostic lines.
    assert context and context[-1].startswith("assert "), "expected pytest assertion explanation"
    return json.loads(line), [line.removeprefix("  ") for line in context[:-1]]


def _expected_context(mode):
    return {
        "fixed_stderr": ["Recording failed: recording I/O or decoding failed."],
        "release_stderr": ["Recording failed: recording release discovery failed."],
        "transport_stderr": [
            "Recording failed: recording transport or upstream validation failed."
        ],
        "private_stderr": [],
    }.get(mode, ["Recording failed: Controlled upstream request refused.."])


def _check_case(case):
    name, _, parameters = case.attrib["name"].partition("[")
    (mode,) = set(parameters.rstrip("]").split("-")) & set(RELATION_MODES)
    if mode == "healthy":
        assert case.find("failure") is None
        assert "Recorder evidence:" not in ElementTree.tostring(case, encoding="unicode")
        return name, mode
    # Canonical JSON comparison also distinguishes true from 1, and 1.0 from 1.
    record, context = _record(case)
    if json.dumps(record, sort_keys=True) != json.dumps(_expected(mode, name), sort_keys=True):
        pytest.fail(
            f"recorder JUnit evidence disagrees with the closed fixture contract: {name}/{mode}"
        )
    if context != _expected_context(mode):
        pytest.fail(f"recorder JUnit stderr context disagrees with the allowlist: {name}/{mode}")
    return name, mode


def test_recorder_junit_distinguishes_refusals_without_private_data(pytester):
    _copy_recorder_cases(pytester.path)
    result = pytester.runpytest_subprocess(
        f"test_record_selection.py::{UTF8}",
        *(f"test_record_selection.py::{RELATION}[{mode}-relation2]" for mode in RELATION_MODES),
        "-p",
        "recorder_evidence_controls",
        "-p",
        "no:rerunfailures",
        "--junitxml=selftest.xml",
        timeout=60,
    )
    text = (pytester.path / "selftest.xml").read_text()
    if any(sentinel in text for sentinel in SENTINELS):
        pytest.fail("private sentinel in the complete recorder JUnit artifact")
    if PRIVATE_REPLY_FIXTURE_FAILURE in text:
        pytest.fail("recorder privacy fixture failed before the modeled timeout")
    root = ElementTree.fromstring(text)  # noqa: S314 - local pytest output, not external input.
    assert {_check_case(case) for case in root.iter("testcase")} == {
        (UTF8, mode) for mode in UTF8_MODES
    } | {(RELATION, mode) for mode in RELATION_MODES}
    result.assert_outcomes(passed=2, failed=12)


def test_recorder_report_saturates_both_receiver_counts(monkeypatch):
    report = observe_recorder(monkeypatch)
    receiver = SimpleNamespace(contacts=256, requests=range(256))
    record = json.loads(report(receiver, "").removeprefix("Recorder evidence: "))
    assert (record["contacts"], record["requests"]) == (255, 255)
