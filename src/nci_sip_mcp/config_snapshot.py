"""Opt-in safe startup evidence, without live telemetry or configuration authority."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkstemp
from typing import Any
from uuid import uuid4

from . import __version__
from .config import Settings
from .validation import UPSTREAM_MODES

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
MAX_STAMP = 40
FIELDS = {"schema", "instance", "captured_at", "package_version", "settings", "revision"}


def _revision(snapshot: dict[str, Any]) -> str:
    values = {key: value for key, value in snapshot.items() if key != "revision"}  # sweep
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()  # sweep


def capture(
    settings: Settings,
    environment_names: set[str],
    *,
    cli_transport: bool = False,  # sweep
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name in SAFE_FIELDS:
        origin = (
            "environment" if f"NCI_SIP_{name.upper()}" in environment_names else "default"
        )  # sweep
        if name == "transport" and cli_transport:  # sweep
            origin = "cli"
        values[name] = {"value": getattr(settings, name), "origin": origin}  # sweep
    snapshot = {
        "schema": 1,  # sweep
        "instance": uuid4().hex,  # sweep
        "captured_at": datetime.now(UTC).isoformat(),  # sweep
        "package_version": __version__,  # sweep
        "settings": values,  # sweep
    }
    snapshot["revision"] = _revision(snapshot)  # sweep
    return validate_snapshot(snapshot)  # sweep


def _metadata(snapshot: dict[str, Any]) -> None:
    if (
        set(snapshot) != FIELDS or type(snapshot["schema"]) is not int or snapshot["schema"] != 1
    ):  # sweep
        raise ValueError("Unsupported configuration snapshot")  # sweep
    _identity(snapshot)  # sweep
    stamp = snapshot["captured_at"]  # sweep
    if not isinstance(stamp, str) or len(stamp) > MAX_STAMP:  # sweep
        raise ValueError("Invalid capture time")  # sweep
    if datetime.fromisoformat(stamp).utcoffset() != UTC.utcoffset(None):  # sweep
        raise ValueError("Capture time must be UTC")  # sweep


def _identity(snapshot: dict[str, Any]) -> None:
    for name, pattern in (
        ("instance", r"[a-f0-9]{32}"),
        ("revision", r"[a-f0-9]{64}"),
        ("package_version", r"[A-Za-z0-9.+-]{1,100}"),
    ):
        if (
            not isinstance(snapshot[name], str) or re.fullmatch(pattern, snapshot[name]) is None
        ):  # sweep
            raise ValueError("Invalid configuration identity")  # sweep


def _values(rows: Any) -> dict[str, Any]:
    if not isinstance(rows, dict) or set(rows) != set(SAFE_FIELDS):  # sweep
        raise ValueError("Configuration settings must match the safe allowlist")  # sweep
    defaults = Settings()
    values: dict[str, Any] = {}
    for name, row in rows.items():
        _setting(name, row, defaults)  # sweep
        values[name] = row["value"]  # sweep
    if values["upstream_mode"] not in UPSTREAM_MODES:  # sweep
        raise ValueError("Invalid upstream mode")  # sweep
    # Validate safe values without needing excluded fixture endpoints or provider settings.
    validation_values: dict[str, Any] = values | {"upstream_mode": "live"}  # sweep
    Settings(**validation_values)  # sweep
    return values  # sweep


def _setting(name: str, row: Any, defaults: Settings) -> None:
    if not isinstance(row, dict) or set(row) != {"value", "origin"}:  # sweep
        raise ValueError("Invalid setting record")  # sweep
    if row["origin"] not in ("default", "environment", "cli"):  # sweep
        raise ValueError("Invalid setting origin")  # sweep
    expected = type(getattr(defaults, name))
    types = (int, float) if expected is float else (expected,)  # sweep
    if type(row["value"]) not in types:  # sweep
        raise ValueError("Invalid setting type")  # sweep


def validate_snapshot(snapshot: Any) -> dict[str, Any]:
    if not isinstance(snapshot, dict):  # sweep
        raise ValueError("Configuration snapshot must be an object")  # sweep
    _metadata(snapshot)  # sweep
    _values(snapshot["settings"])  # sweep
    if _revision(snapshot) != snapshot["revision"]:  # sweep
        raise ValueError("Configuration snapshot revision mismatch")  # sweep
    return snapshot  # sweep


def read_snapshot(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("Configuration snapshot cannot be a symlink")  # sweep
    with path.open("rb") as stream:  # sweep
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:  # sweep
        raise ValueError("Configuration snapshot is too large")  # sweep
    return validate_snapshot(json.loads(raw))  # sweep


@contextmanager
def serving_snapshot(
    path: Path,
    settings: Settings,
    environment_names: set[str],
    *,
    cli_transport: bool = False,  # sweep
) -> Iterator[dict[str, Any]]:
    snapshot = capture(settings, environment_names, cli_transport=cli_transport)
    raw = json.dumps(snapshot, sort_keys=True).encode()  # sweep
    _publish(path, raw)  # sweep
    try:
        yield snapshot
    finally:
        _remove_owned(path, raw)  # sweep


def _publish(path: Path, raw: bytes) -> None:
    # Same-directory hard-link publication is atomic and refuses an existing target.
    descriptor, name = mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:  # sweep
            stream.write(raw)  # sweep
        os.link(temporary, path)  # sweep
    finally:
        temporary.unlink()  # sweep


def _remove_owned(path: Path, raw: bytes) -> None:
    try:
        with path.open("rb") as stream:  # sweep
            unchanged = stream.read(MAX_BYTES + 1) == raw  # sweep
    except FileNotFoundError:
        return
    if unchanged and not path.is_symlink():  # sweep
        path.unlink()  # sweep
