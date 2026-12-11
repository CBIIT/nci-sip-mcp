"""Classify Mutmut's retained raw exits under the repository gate policy."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

type Outcome = Literal["KILLED", "SURVIVED", "NO_TESTS", "TIMEOUT", "INFRA"]

# Raw Mutmut 3.10.0 timeout statuses, including the SIGXCPU representations.
TIMEOUT_CODES = frozenset((-24, 24, 36, 152, 255))


@dataclass(frozen=True, slots=True)
class Verdict:
    key: str
    exit_code: int | None
    outcome: Outcome
    blocking: bool


def outcome_of(exit_code: int | None) -> Outcome:
    if exit_code == 1:
        return "KILLED"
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


def verdict_for(key: str, exit_code: int | None, changed_file: bool, touched: set[str]) -> Verdict:
    outcome = outcome_of(exit_code)
    return Verdict(
        key=key,
        exit_code=exit_code,
        outcome=outcome,
        blocking=blocks(
            outcome, changed_file=changed_file, touched_function=mutant_owner(key) in touched
        ),
    )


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("meta", type=Path, help="Raw Mutmut .meta file for one source file")
    parser.add_argument("--changed-file", action="store_true")
    parser.add_argument("--touched", action="append", default=[], metavar="FUNCTION_KEY")
    args = parser.parse_args()
    if args.touched and not args.changed_file:
        parser.error("--touched requires --changed-file")
    touched = set(args.touched)
    try:
        exits = raw_exits(args.meta)
        verdicts = [
            verdict_for(key, exits[key], args.changed_file, touched) for key in sorted(exits)
        ]
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps([asdict(row) for row in verdicts]))
    return int(any(row.blocking for row in verdicts))


if __name__ == "__main__":
    raise SystemExit(main())
