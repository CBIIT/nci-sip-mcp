"""Capture the clean pytest roster and timings used by the Mutmut bridge."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripts.operator_files import write_json

PHASES = {"setup", "call", "teardown"}


class Timings:
    def __init__(self, output: Path) -> None:
        self.output = output
        self.phases: dict[str, dict[str, float]] = {}

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        # A subtest has a separate report but shares the enclosing node's place in the roster.
        if type(report) is pytest.TestReport and report.passed:
            self.phases.setdefault(report.nodeid, {})[report.when] = report.duration

    def pytest_sessionfinish(self, exitstatus: pytest.ExitCode) -> None:
        if exitstatus == pytest.ExitCode.OK:
            write_json(
                self.output,
                {
                    node: sum(times.values())
                    for node, times in self.phases.items()
                    if times.keys() == PHASES
                },
            )


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--mutmut-roster", type=Path, help="Write clean baseline node durations")


def pytest_configure(config: pytest.Config) -> None:
    output = config.getoption("--mutmut-roster")
    if output is None or hasattr(config, "workerinput"):
        return
    # xdist forwards reports to the controller, which alone owns the output.
    if output.exists() or output.is_symlink():
        raise pytest.UsageError(f"Mutmut roster requires a fresh output path: {output}")
    config.pluginmanager.register(Timings(output))
