"""Opt-in safe startup evidence, without live telemetry or configuration authority."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkstemp
from typing import Any
from uuid import uuid4

from . import __version__
from .config import Settings

# Newly introduced settings are excluded unless deliberately added here.
READ_ONLY = (
    "profile",
    "upstream_mode",
    "release_channel",
    "transport",
    "http_sessions",
    "http_require_index",
)
PROPOSABLE = (
    "timeout_seconds",
    "match_timeout_seconds",
    "evs_max_attempts",
    "evs_retry_backoff_seconds",
    "evs_max_response_bytes",
    "index_batch_size",
    "log_level",
)
SAFE_FIELDS = READ_ONLY + PROPOSABLE
MAX_BYTES = 16384


def _revision(snapshot: dict[str, Any]) -> str:
    # The serving path supplies validated settings; capture adds the revision afterwards.
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def capture(
    settings: Settings, environment_names: set[str], *, cli_transport: bool = False
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name in SAFE_FIELDS:
        origin = "environment" if f"NCI_SIP_{name.upper()}" in environment_names else "default"
        if name == "transport" and cli_transport:
            origin = "cli"
        values[name] = {"value": getattr(settings, name), "origin": origin}
    values["evs_effective_max_attempts"] = {
        "value": settings.effective_evs_max_attempts,
        "origin": "derived",
    }
    snapshot = {
        "schema": 1,
        "instance": uuid4().hex,
        "captured_at": datetime.now(UTC).isoformat(),
        "package_version": __version__,
        "settings": values,
    }
    snapshot["revision"] = _revision(snapshot)
    # Installed metadata can pass the client's label check but not the snapshot format.
    version = snapshot["package_version"]
    if re.fullmatch(r"[A-Za-z0-9.+-]{1,100}", version) is None:
        raise ValueError("Invalid configuration identity")
    return snapshot


@contextmanager
def serving_snapshot(
    path: Path, settings: Settings, environment_names: set[str], *, cli_transport: bool = False
) -> Iterator[dict[str, Any]]:
    snapshot = capture(settings, environment_names, cli_transport=cli_transport)
    raw = json.dumps(snapshot, sort_keys=True).encode()

    def stop(number: int, _frame: object) -> None:
        # The default action ends the process without the clean-up below.
        _remove_owned(path, raw)
        signal.signal(number, signal.SIG_DFL)
        signal.raise_signal(number)

    # Only the default action ends the process, and the kernel drops it for PID 1. A server that
    # keeps serving after SIGTERM must keep its snapshot, or another one takes the path.
    ends = signal.getsignal(signal.SIGTERM) is signal.SIG_DFL and os.getpid() != 1
    if ends:
        signal.signal(signal.SIGTERM, stop)
    try:
        _publish(path, raw)
        yield snapshot
    finally:
        _remove_owned(path, raw)
        if ends:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _publish(path: Path, raw: bytes) -> None:
    # Same-directory hard-link publication is atomic and refuses an existing target.
    descriptor, name = mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
        os.link(temporary, path)
    finally:
        temporary.unlink()


def _remove_owned(path: Path, raw: bytes) -> None:
    try:
        with path.open("rb") as stream:
            unchanged = stream.read(MAX_BYTES + 1) == raw
    except FileNotFoundError:
        return
    if unchanged and not path.is_symlink():
        path.unlink()
