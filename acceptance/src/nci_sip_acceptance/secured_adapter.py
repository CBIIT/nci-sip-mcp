"""Read the private port publication of a harness-owned secured fixture adapter."""

from __future__ import annotations

import os
import stat
import subprocess
import time
from contextlib import suppress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

# Preserve the secured adapter's existing cold-start allowance. Re-measure with four
# workers before reducing it; publication and the first HTTP response share this budget.
START_SECONDS = 15
# Bound file observations to twenty per second while also waking immediately on child exit.
PUBLICATION_CHECK_SECONDS = 0.05
# A TCP port has at most five decimal digits. Read one extra byte to reject oversized input.
PORT_DIGITS = 5
MAX_PORT = 65535


def read_endpoint(path: Path) -> str:
    """Read once, validate without accepting a child-supplied host, and build loopback."""
    # A FIFO without a writer would block on open before we could reject its type.
    # Refuse a link at the publication path during open, not in a separate path check.
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        mode = os.fstat(descriptor).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError("secured adapter port file must be a regular file")
        if stat.S_IMODE(mode) & 0o077:
            raise ValueError("secured adapter port file must be owner-only")
        raw = os.read(descriptor, PORT_DIGITS + 1)
    finally:
        os.close(descriptor)
    if not raw.isdigit() or len(raw) > PORT_DIGITS:
        raise ValueError("invalid secured adapter port record")
    port = int(raw)
    if not 1 <= port <= MAX_PORT:
        raise ValueError("invalid secured adapter port record")
    return f"http://127.0.0.1:{port}"


def published_endpoint(process: subprocess.Popen[bytes], path: Path, deadline: float) -> str:
    """Wait for atomic publication or process exit; never retry a malformed record."""
    # A dangling link is a malformed publication, not a missing entry.
    while not path.exists(follow_symlinks=False):
        remaining = deadline - time.monotonic()
        if process.poll() is not None or remaining <= 0:
            raise RuntimeError("Secured fixture adapter did not publish its port")
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=min(PUBLICATION_CHECK_SECONDS, remaining))
    return read_endpoint(path)
