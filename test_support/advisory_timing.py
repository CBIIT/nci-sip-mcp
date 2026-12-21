"""Shorten advisory TERM grace without shortening final cleanup."""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

from scripts.validation import advisory_command as runner


@contextmanager
def ordinary_grace(seconds: float) -> Iterator[None]:
    cleanup = runner._cleanup_group

    def cleanup_with_short_grace(owner: runner._Owner, deadline: float, grace: float) -> None:
        cleanup(owner, deadline, seconds if grace == runner.STOP_SECONDS else grace)

    with patch.object(runner, "_cleanup_group", cleanup_with_short_grace):
        yield
