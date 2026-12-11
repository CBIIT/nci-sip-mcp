"""Run tests from their usual checkout directory while retaining Mutmut's collection IDs."""

from __future__ import annotations

from contextlib import chdir
from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--mutmut-test-cwd", type=Path, help="Checkout directory for test execution")


@pytest.hookimpl(wrapper=True)
def pytest_runtestloop(session: pytest.Session):
    directory = session.config.getoption("--mutmut-test-cwd")
    if directory is None:
        return (yield)
    # Collection must keep the repo/ prefix in its node IDs so Mutmut can reuse seeded stats.
    with chdir(directory):
        return (yield)
