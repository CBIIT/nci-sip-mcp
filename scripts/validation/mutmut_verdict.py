"""Classify Mutmut's retained raw exits under the repository gate policy."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Literal, TypedDict

type Outcome = Literal["KILLED", "SURVIVED", "NO_TESTS", "TIMEOUT", "INFRA"]
type FailurePhase = Literal["collection", "setup", "call", "teardown"]

# Raw Mutmut 3.10.0 timeout statuses, including the SIGXCPU representations.
TIMEOUT_CODES = frozenset((-24, 24, 36, 152, 255))


class Failure(TypedDict):
    node: str
    phase: FailurePhase
    kind: str


def evidence_path(directory: Path, key: str) -> Path:
    return directory / (sha256(key.encode()).hexdigest() + ".json")


def is_call_assertion(row: object, clean: set[str], completed: list[object]) -> bool:
    if not isinstance(row, dict) or row.keys() != {"node", "phase", "kind"}:
        return False
    node = row["node"]
    return (
        row["phase"] == "call"
        and row["kind"] == "assertion"
        and isinstance(node, str)
        and node in clean
        and node in completed
    )


def verified_failure(directory: Path, key: str, clean: set[str]) -> bool:
    path = evidence_path(directory, key)
    if not path.is_file():
        return False
    report = json.loads(path.read_text(), object_pairs_hook=unique_fields)
    if not isinstance(report, dict) or report.get("key") != key:
        return False
    status = report.get("status")
    if type(status) is not int or status != 1:
        return False
    return completed_assertions(report.get("failures"), report.get("completed"), clean)


def completed_assertions(failures: object, completed: object, clean: set[str]) -> bool:
    return (
        isinstance(failures, list)
        and bool(failures)
        and isinstance(completed, list)
        and all(is_call_assertion(row, clean, completed) for row in failures)
    )


def outcome_of(exit_code: int | None, *, verified: bool = False) -> Outcome:
    if exit_code == 1:
        return "KILLED" if verified else "INFRA"
    if exit_code == 0:
        return "SURVIVED"
    if exit_code in (5, 33):
        return "NO_TESTS"
    if exit_code in TIMEOUT_CODES:
        return "TIMEOUT"
    # Missing output and pytest internal errors never stand in for observed assertion failures.
    return "INFRA"


def blocks(outcome: Outcome, *, changed_file: bool, touched_function: bool) -> bool:
    if outcome == "INFRA":
        return True
    if outcome == "TIMEOUT":
        return changed_file
    return touched_function and outcome in ("SURVIVED", "NO_TESTS")


def mutant_owner(key: str) -> str:
    function, marker, variant = key.rpartition("__mutmut_")
    if not function or not marker or not variant.isascii() or not variant.isdecimal():
        raise ValueError(f"Invalid mutant key: {key}")
    return function


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate Mutmut metadata field: {key}")
        result[key] = value
    return result


def raw_exits(meta: Path) -> dict[str, int | None]:
    data = json.loads(meta.read_text(), object_pairs_hook=unique_fields)
    if not isinstance(data, dict) or not isinstance(exits := data.get("exit_code_by_key"), dict):
        raise ValueError("Missing Mutmut raw exit code mapping")
    result: dict[str, int | None] = {}
    for key, value in exits.items():
        if value is not None and type(value) is not int:
            raise ValueError(f"Invalid raw exit code for {key}")
        result[key] = value
    return result
