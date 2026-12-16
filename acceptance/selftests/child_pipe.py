"""Read owned child milestones without extending the caller's deadline."""

import os
import select
import time
from collections.abc import Sequence
from typing import BinaryIO


def read_child_lines(pipes: Sequence[tuple[BinaryIO, bytearray]], deadline: float) -> None:
    pending = {pipe.fileno(): frame for pipe, frame in pipes}
    while pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        ready, _, _ = select.select(list(pending), [], [], remaining)
        if not ready:
            return
        for descriptor in ready:
            # A buffered readline could wait past the deadline or consume the next result.
            byte = os.read(descriptor, 1)
            pending[descriptor].extend(byte)
            if byte in (b"", b"\n"):
                del pending[descriptor]
