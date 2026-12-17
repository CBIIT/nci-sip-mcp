"""Keep mutation process tests fast without shortening their final cleanup deadline."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import patch

from scripts.validation import mutation_run as runner

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def ordinary_grace(seconds: float) -> Iterator[None]:
    """Shorten ordinary TERM grace, not cooperative worker grace or the KILL/reap deadline."""
    cleanup = runner._cleanup_group

    def cleanup_with_short_grace(owner: runner._Owner, deadline: float, grace: float) -> None:
        cleanup(owner, deadline, seconds if grace == runner.STOP_SECONDS else grace)

    with patch.object(runner, "_cleanup_group", cleanup_with_short_grace):
        yield
