"""Classify Mutmut's retained raw exits under the repository gate policy."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Literal, TypedDict, TypeGuard, get_args

type Outcome = Literal["KILLED", "SURVIVED", "NO_TESTS", "TIMEOUT", "INFRA"]
type FailurePhase = Literal["collection", "setup", "call", "teardown"]
type FailureCategory = Literal["exception", "timeout", "connection", "unknown"]
type FailureOutcome = Literal["KILLED", "TIMEOUT", "INFRA"]

# Raw Mutmut 3.10.0 timeout statuses, including the SIGXCPU representations.
TIMEOUT_CODES = frozenset((-24, 24, 36, 152, 255))


class Failure(TypedDict):
    node: str
    phase: FailurePhase
    kind: str
    category: FailureCategory


def evidence_path(directory: Path, key: str) -> Path:
    return directory / (sha256(key.encode()).hexdigest() + ".json")


def is_failure(row: object) -> TypeGuard[Failure]:
    return (
        isinstance(row, dict)
        and row.keys() == {"node", "phase", "kind", "category"}
        and isinstance(row["node"], str)
        and isinstance(row["kind"], str)
        and row["phase"] in get_args(FailurePhase.__value__)
        and row["category"] in get_args(FailureCategory.__value__)
    )


def failure_outcome(directory: Path, key: str, clean: set[str], status: int) -> FailureOutcome:
    path = evidence_path(directory, key)
    if not path.is_file():
        return "INFRA"
    report = json.loads(path.read_text(), object_pairs_hook=unique_fields)
    if not isinstance(report, dict) or report.get("key") != key:
        return "INFRA"
    recorded_status = report.get("status")
    if type(recorded_status) is not int or recorded_status != status:
        return "INFRA"
    completed = report.get("completed")
    if not isinstance(completed, list):
        return "INFRA"
    return classify_failures(report.get("failures"), completed, clean, status)


def classify_failures(
    failures: object, completed: list[object], clean: set[str], status: int
) -> FailureOutcome:
    rows = validated_failures(failures)
    if not rows:
        return "INFRA"
    if any(row["category"] == "timeout" for row in rows):
        return "TIMEOUT"
    if status == 1 and all(is_clean_call(row, clean, completed) for row in rows):
        return "KILLED"
    return "INFRA"


def validated_failures(failures: object) -> list[Failure]:
    if not isinstance(failures, list):
        return []
    rows = [row for row in failures if is_failure(row)]
    return rows if len(rows) == len(failures) else []


def is_clean_call(row: Failure, clean: set[str], completed: list[object]) -> bool:
    return (
        row["phase"] == "call"
        and row["category"] == "exception"
        and row["node"] in clean
        and row["node"] in completed
    )


def outcome_of(exit_code: int | None) -> Outcome:
    if exit_code == 0:
        return "SURVIVED"
    if exit_code in (5, 33):
        return "NO_TESTS"
    if exit_code in TIMEOUT_CODES:
        return "TIMEOUT"
    # Missing output and pytest failures without receipts do not establish kills.
    return "INFRA"


def blocks(outcome: Outcome, *, touched_function: bool) -> bool:
    if outcome == "INFRA":
        return True
    return touched_function and outcome in ("TIMEOUT", "SURVIVED", "NO_TESTS")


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
