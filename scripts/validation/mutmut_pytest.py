"""Run tests from their usual checkout directory while retaining Mutmut's collection IDs."""

from __future__ import annotations

import os
from contextlib import chdir
from pathlib import Path

import pytest
from scripts.operator_files import write_json
from scripts.validation.mutmut_verdict import Failure, FailurePhase, evidence_path


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--mutmut-test-cwd", type=Path, help="Checkout directory for test execution")


class FailedCalls:
    def __init__(self, output: Path, key: str) -> None:
        self.output = output
        self.key = key
        self.failures: list[Failure] = []
        self.completed: set[str] = set()

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.record(report.nodeid, "collection", "collection error")

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        report = yield
        if report.failed:
            exception = call.excinfo.value if call.excinfo is not None else None
            kind = type(exception)
            # Grouped errors (including grouped transport exceptions) are not assertions.
            if report.when == "call" and direct_assertion(exception):
                self.record(item.nodeid, "call", "assertion")
            else:
                self.record(item.nodeid, report.when, f"{kind.__module__}.{kind.__qualname__}")
        return report

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "teardown" and report.passed:
            self.completed.add(report.nodeid)

    def record(self, node: str, phase: FailurePhase, kind: str) -> None:
        self.failures.append({"node": node, "phase": phase, "kind": kind})

    def pytest_sessionfinish(self, exitstatus: pytest.ExitCode) -> None:
        if not self.failures:
            return
        path = evidence_path(self.output, self.key)
        if path.exists():
            raise ValueError(f"Duplicate pytest invocation for mutant {self.key}")
        write_json(
            path,
            {
                "key": self.key,
                "status": int(exitstatus),
                "failures": self.failures,
                "completed": sorted(self.completed),
            },
        )


def direct_assertion(exception: BaseException | None) -> bool:
    return (
        exception is not None
        and type(exception) in (AssertionError, pytest.fail.Exception)
        and exception.__cause__ is None
        and exception.__context__ is None
    )


def pytest_configure(config: pytest.Config) -> None:
    key = os.environ.get("MUTANT_UNDER_TEST", "")
    if "__mutmut_" not in key:
        return  # Clean/test-discovery runs may share the engine parent's environment.
    # Nested pytest children can inherit MUTANT_UNDER_TEST, but not the evidence sink.
    destination = os.environ.pop("NCI_SIP_MUTMUT_TEST_EVIDENCE", None)
    if destination:
        config.pluginmanager.register(FailedCalls(Path(destination), key))


@pytest.hookimpl(wrapper=True)
def pytest_runtestloop(session: pytest.Session):
    directory = session.config.getoption("--mutmut-test-cwd")
    if directory is None:
        return (yield)
    # Collection must keep the repo/ prefix in its node IDs so Mutmut can reuse seeded stats.
    with chdir(directory):
        return (yield)
