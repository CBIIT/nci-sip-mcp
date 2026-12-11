"""Run tests from their usual checkout directory while retaining Mutmut's collection IDs."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import chdir
from pathlib import Path
from subprocess import TimeoutExpired

import pytest
from anyio import BrokenResourceError, ClosedResourceError
from httpx2 import ConnectError, TimeoutException
from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT
from scripts.operator_files import write_json
from scripts.validation.mutmut_verdict import Failure, FailureCategory, FailurePhase, evidence_path

from nci_sip_mcp.bounds import CallDeadlineError
from nci_sip_mcp.errors import RequestPolicyError
from nci_sip_mcp.http_client import UpstreamTimeoutError

TIMEOUT_ERRORS = (
    TimeoutError,
    TimeoutExpired,
    TimeoutException,
    UpstreamTimeoutError,
    CallDeadlineError,
)
CONNECTION_ERRORS = (
    ConnectError,
    BrokenPipeError,
    ConnectionResetError,
    BrokenResourceError,
    ClosedResourceError,
)
MCP_EXCLUSIONS: dict[int, FailureCategory] = {
    CONNECTION_CLOSED: "connection",
    REQUEST_TIMEOUT: "timeout",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--mutmut-test-cwd", type=Path, help="Checkout directory for test execution")


class FailedCalls:
    def __init__(self, output: Path, key: str) -> None:
        self.output = output
        self.key = key
        self.failures: list[Failure] = []
        self.completed: set[str] = set()

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(self, collector: pytest.Collector):
        report = yield
        if report.failed:
            # Pytest removes the CallInfo before sending pytest_collectreport.
            call = getattr(report, "call", None)
            self.record(collector.nodeid, "collection", call_exception(call))
        return report

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        report = yield
        if report.failed:
            self.record(item.nodeid, report.when, call_exception(call))
        return report

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "teardown" and report.passed:
            self.completed.add(report.nodeid)

    def record(self, node: str, phase: FailurePhase, exception: BaseException | None) -> None:
        kind = type(exception)
        self.failures.append(
            {
                "node": node,
                "phase": phase,
                "kind": f"{kind.__module__}.{kind.__qualname__}",
                "category": failure_category(exception),
            }
        )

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


def call_exception(call: pytest.CallInfo | None) -> BaseException | None:
    return call.excinfo.value if call is not None and call.excinfo is not None else None


def exception_chain(first: BaseException) -> Iterator[BaseException]:
    pending = [first]
    seen: set[int] = set()
    while pending:
        error = pending.pop()
        if id(error) in seen:
            continue
        seen.add(id(error))
        yield error
        pending.extend(cause for cause in (error.__cause__, error.__context__) if cause is not None)
        if isinstance(error, BaseExceptionGroup):
            pending.extend(error.exceptions)


def exception_category(error: BaseException) -> FailureCategory:
    from mcp.shared.exceptions import MCPError  # noqa: PLC0415 - do not preload SDK streams

    if isinstance(error, TIMEOUT_ERRORS) or (
        isinstance(error, RequestPolicyError) and error.reason == "deadline"
    ):
        return "timeout"
    if isinstance(error, CONNECTION_ERRORS):
        return "connection"
    if isinstance(error, MCPError):
        return MCP_EXCLUSIONS.get(error.code, "exception")
    return "exception"


def failure_category(exception: BaseException | None) -> FailureCategory:
    if exception is None:
        return "unknown"
    categories = {exception_category(error) for error in exception_chain(exception)}
    if "timeout" in categories:
        return "timeout"
    if "connection" in categories:
        return "connection"
    return "exception"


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
