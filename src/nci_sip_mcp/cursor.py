"""Opaque positions bound to arguments, optional index identity or a caDSR list fingerprint."""

import base64
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .errors import InputValidationError
from .validation import RELEASE_FORM

MAX_CURSOR_LENGTH = 8192


@dataclass(frozen=True, slots=True)
class Position:
    offset: int = 0
    build_id: str | None = None
    fingerprint: str | None = None


def encode(
    arguments: dict[str, Any],
    offset: int,
    build_id: str | None = None,
    *,
    fingerprint: str | None = None,
) -> str:
    record = {"v": 1, "arguments": arguments, "offset": offset}
    if build_id is not None:
        record["build"] = build_id
    if fingerprint is not None:
        # Accepted local selectors can nearly fill the token. Keep caDSR argument binding
        # compact rather than reducing their accepted size or increasing the token ceiling.
        del record["arguments"]
        record["argumentsHash"] = _digest(arguments)
        record["fingerprint"] = fingerprint
    # UTF-8 keeps accepted Unicode filter text within the existing token ceiling; v1 and
    # decoding of older escaped JSON are unchanged (#294).
    payload = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode(
    token: str | None,
    arguments: dict[str, Any],
    *,
    indexed: bool = False,
    fingerprinted: bool = False,
) -> Position:
    if token is None:
        return Position()
    payload = _payload(token)
    fingerprint = _fingerprint(payload, fingerprinted)
    field = "arguments"
    expected: object = arguments
    if fingerprinted:
        field = "argumentsHash"
        expected = _digest(arguments)
    if payload.get("v") != 1 or payload.get(field) != expected:
        raise InputValidationError("The cursor does not continue these applied arguments", "cursor")
    offset = payload.get("offset")
    if type(offset) is not int or offset <= 0:
        raise InputValidationError("The cursor has an invalid position", "cursor")
    return Position(offset, _build_id(payload, indexed), fingerprint)


def list_fingerprint(identities: Sequence[str | tuple[str, str]]) -> str:
    """Hash ordered caDSR names or item keys, excluding content and per-call provenance."""
    normalized: list[str | tuple[str, str]] = []
    for identity in identities:
        if isinstance(identity, str):
            normalized.append(identity)
        else:
            identifier, version = identity
            whole, _, fraction = version.partition(".")
            # caDSR versions compare numerically; string operations avoid Decimal context
            # rounding and leave the version spelling in returned content untouched.
            whole = whole.lstrip("0") or "0"
            fraction = fraction.rstrip("0")
            normalized.append((identifier, whole + ("." + fraction if fraction else "")))
    return _digest(normalized)


def _digest(value: Mapping[str, object] | Sequence[str | tuple[str, str]]) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()


def _fingerprint(payload: Mapping[str, object], required: bool) -> str | None:
    if not required:
        return None
    value = payload.get("fingerprint")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise InputValidationError(
            "The cursor has no valid list fingerprint. Restart the list without a cursor.",
            "cursor",
        )
    return value


def validate_before_selection(
    token: str | None, arguments: dict[str, Any], *, indexed: bool = False
) -> None:
    """Check a continuation locally before discovering an omitted release.

    Only release equality waits for discovery; the cursor never selects that release.
    The caller must decode again with the independently selected effective release.
    """
    if token is None:
        return
    if arguments.get("release") is None:
        recorded = _payload(token).get("arguments")
        release = recorded.get("release") if isinstance(recorded, dict) else None
        if not isinstance(release, str) or not re.fullmatch(RELEASE_FORM, release):
            raise InputValidationError("The cursor has no valid release identity", "cursor")
        arguments = arguments | {"release": release}
    decode(token, arguments, indexed=indexed)


def _build_id(payload: dict[str, Any], indexed: bool) -> str | None:
    build = payload.get("build")
    if indexed:
        if not isinstance(build, str) or not re.fullmatch(r"[0-9a-f]{32}", build):
            raise InputValidationError("The cursor has no valid index build identity", "cursor")
    elif "build" in payload:
        raise InputValidationError("An indexed cursor cannot continue this tool or mode", "cursor")
    return build


def _payload(token: str) -> dict[str, Any]:
    if not token or len(token) > MAX_CURSOR_LENGTH:
        raise InputValidationError("The cursor is empty or too long", "cursor")
    try:
        value = json.loads(base64.b64decode(token, altchars=b"-_", validate=True))
    except ValueError, UnicodeError, RecursionError:
        raise InputValidationError("The cursor is malformed", "cursor") from None
    if not isinstance(value, dict):
        raise InputValidationError("The cursor is not a continuation record", "cursor")
    return value
