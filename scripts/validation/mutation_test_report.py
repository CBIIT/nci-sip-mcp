"""Observed per-test kills; coverage and reviewed equivalents never supply kill credit."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

from scripts.validation.mutation_run import DOMAINS
from scripts.validation.mutation_source import Mutant, git
from scripts.validation.mutation_test_scope import canonical_test, changed_tests
from scripts.vocabulary import (
    MUTATION_METADATA_OUTCOMES,
    MUTATION_OUTCOMES,
    MUTATION_PASSING,
    MUTATION_REPORT_MODES,
    MutationTestStatus,
)

KEY_FIELDS = ("file", "qualname", "operator", "site", "context", "original", "mutated")
REASONS = re.compile(r"<!--\s*mutation-test-reasons\s*\n(.*?)\n\s*-->", re.DOTALL)


class TestReport(TypedDict):
    outcome: Literal["TEST_REPORT"]
    test: str
    kills: list[dict[str, str]]
    status: MutationTestStatus
    reason: NotRequired[str]


class CatalogueReport(TypedDict):
    version: int
    sha: str
    inputs: str
    tests: list[str]
    mutants: list[dict[str, str]]


def strings(value: object, label: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    result = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{label} must contain strings")
        result.append(item)
    return result


def key_record(row: Mapping[str, object]) -> dict[str, str]:
    result = {}
    for field in KEY_FIELDS:
        value = row.get(field)
        # source.site_address uses an empty address for a module's direct statement.
        module_site = field == "site" and row.get("qualname") == "<module>"
        if not isinstance(value, str) or (not value and not module_site):
            raise ValueError("Mutation key fields must be nonempty strings")
        result[field] = value
    return result


def key_text(row: Mapping[str, object]) -> str:
    return json.dumps(key_record(row))


def unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate mutation-test reason")
        result[name] = value
    return result


def reason_body() -> str | None:
    return os.environ.get("MUTATION_TEST_REASONS")


def parse_reasons(body: str | None) -> dict[str, str]:
    body = body or ""
    blocks = REASONS.findall(body)
    if len(re.findall(r"<!--\s*mutation-test-reasons\b", body)) != len(blocks):
        raise ValueError("Malformed mutation-test-reasons block")
    if not blocks:
        return {}
    if len(blocks) != 1:
        raise ValueError("Supply one mutation-test-reasons block")
    value: object = json.loads(blocks[0], object_pairs_hook=unique_pairs)
    if not isinstance(value, dict):
        raise ValueError("Mutation-test reasons must be an object")
    return {name: valid_reason(reason) for name, reason in value.items()}


def valid_reason(reason: object) -> str:
    if not isinstance(reason, str):
        raise ValueError("Mutation-test reasons need text")
    kind, separator, explanation = reason.partition(":")
    if kind not in {"configuration", "documentation-consistency"} or not separator:
        raise ValueError("Only exact-value configuration/documentation reasons qualify")
    if not explanation.strip():
        raise ValueError("Explain the zero-kill test's exact-value contract")
    return reason


def domain_owners(domain: str, nodes: object) -> set[str]:
    if domain not in DOMAINS:
        raise ValueError("Kill evidence has an unknown domain")
    return {canonical_test(domain, node) for node in strings(nodes, "Kill nodes")}


def explicit_owners(row: Mapping[str, object]) -> set[str]:
    value = row.get("test_kills", {})
    if not isinstance(value, dict):
        raise ValueError("Per-test kill evidence must be a domain mapping")
    result = set()
    for domain, nodes in value.items():
        result.update(domain_owners(domain, nodes))
        claimed = strings(nodes, "Kill nodes")
        if claimed and set(claimed) != set(evidence_nodes(row, domain)):
            raise ValueError("Changed-test kill credit differs from its completed call evidence")
    return result


def evidence_nodes(row: Mapping[str, object], domain: str) -> list[str]:
    checks = row.get("test_results", {})
    if not isinstance(checks, dict):
        raise ValueError("Missing changed-test call evidence")
    result = checks.get(domain)
    if not isinstance(result, dict) or (result.get("outcome"), result.get("phase")) != (
        "KILLED",
        "call",
    ):
        raise ValueError("Changed-test kill credit requires a completed failing call")
    return strings(result.get("kill_nodes"), "Completed call kill nodes")


def native_owners(row: Mapping[str, object], tests: set[str]) -> set[str]:
    if row.get("outcome") != "KILLED":
        return set()
    result = explicit_owners(row)
    if result - tests:
        raise ValueError("Foreign changed-test kill credit")
    return result


def reports(
    tests: set[str],
    rows: Iterable[Mapping[str, object]],
    reasons: dict[str, str],
    *,
    required: bool = True,
) -> list[TestReport]:
    if set(reasons) - tests:
        raise ValueError("A mutation-test reason does not name an added or changed test")
    kills: dict[str, list[dict[str, str]]] = {test: [] for test in tests}
    for row in rows:
        for test in native_owners(row, tests) & tests:
            kills[test].append(key_record(row))
    return [test_report(test, kills[test], reasons.get(test), required) for test in sorted(tests)]


def test_report(
    test: str, kills: list[dict[str, str]], reason: str | None, required: bool
) -> TestReport:
    result: TestReport = {
        "outcome": "TEST_REPORT",
        "test": test,
        "kills": sorted(kills, key=key_text),
        "status": "passed"
        if kills
        else "exempt"
        if reason
        else "failed"
        if required
        else "unverified",
    }
    if reason is not None and not kills:
        result["reason"] = reason
    return result


def print_reports(
    tests: set[str], rows: list[dict], body: str | None, *, required: bool = True
) -> bool:
    found = reports(tests, rows, parse_reasons(body), required=required)
    for row in found:
        print(json.dumps(row))
    return any(row["status"] == "failed" for row in found)


def catalogue_identity(root: Path) -> tuple[str, str]:
    """Bind saved results to the commit and the actual bytes of every tracked input."""
    digest = hashlib.sha256()
    paths = subprocess.check_output(
        ["git", "ls-files", "-z"],  # noqa: S607 - fixed Git read of owned checkout
        cwd=root,
        stderr=subprocess.PIPE,
    )
    names = paths.decode().split("\0")
    for name in sorted(filter(None, names)):
        digest.update(name.encode() + b"\0" + (root / name).read_bytes() + b"\0")
    return git(root, "rev-parse", "HEAD").strip(), digest.hexdigest()


def write_catalogue(root: Path, path: Path, tests: set[str], mutants: list[Mutant]) -> None:
    sha, inputs = catalogue_identity(root)
    record: CatalogueReport = {
        "version": 1,
        "sha": sha,
        "inputs": inputs,
        "tests": sorted(tests),
        "mutants": [mutant.key() for mutant in mutants],
    }
    path.write_text(json.dumps(record) + "\n")


def read_catalogue(root: Path, path: Path) -> tuple[set[str], list[dict[str, str]]]:
    value: object = json.loads(path.read_text())
    if not isinstance(value, dict) or set(value) != {
        "version",
        "sha",
        "inputs",
        "tests",
        "mutants",
    }:
        raise ValueError("Invalid resolved mutation catalogue")
    if (type(value["version"]), value["version"]) != (int, 1):
        raise ValueError("Invalid resolved catalogue version")
    if (value["sha"], value["inputs"]) != catalogue_identity(root):
        raise ValueError("Resolved mutation catalogue has another tree identity")
    tests = strings(value["tests"], "Changed tests")
    if len(tests) != len(set(tests)):
        raise ValueError("Duplicate changed test in resolved catalogue")
    return set(tests), catalogue_keys(value["mutants"])


def catalogue_keys(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError("Resolved mutants must be a list")
    result = []
    for item in value:
        if not isinstance(item, dict) or set(item) != set(KEY_FIELDS):
            raise ValueError("Invalid resolved mutation key")
        result.append(key_record(item))
    if len(result) != len({key_text(item) for item in result}):
        raise ValueError("Duplicate resolved mutation key")
    return result


def result_rows(directory: Path, expected: list[dict[str, str]]) -> list[dict]:
    if expected and not directory.is_dir():
        raise ValueError("Missing native mutation result directory")
    rows = []
    for path in sorted(directory.rglob("mutation.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                append_result(rows, json.loads(line))
    if Counter(map(key_text, rows)) != Counter(map(key_text, expected)):
        raise ValueError("Native results do not cover every resolved key exactly once")
    return rows


def append_result(rows: list[dict], value: object) -> None:
    if not isinstance(value, dict):
        raise ValueError("Native result must be an object")
    if value.get("outcome") == "INFRA":
        raise ValueError("Native mutation producer reported infrastructure failure")
    if "site" not in value:
        if value.get("outcome") not in MUTATION_METADATA_OUTCOMES:
            raise ValueError("Unknown native producer metadata")
        return
    if value.get("outcome") not in (*MUTATION_OUTCOMES, "ALLOWLISTED"):
        raise ValueError("Native result has an unknown outcome")
    if value.get("restored") is not True:
        raise ValueError("Native mutation source was not restored")
    rows.append(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--catalogue", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    args = parser.parse_args()
    try:
        required = require_kills()
        root = args.root.resolve()
        tests, expected = read_catalogue(root, args.catalogue)
        if tests != changed_tests(root, args.base, args.head):
            raise ValueError("Resolved catalogue does not identify every changed test")
        rows = result_rows(args.results, expected)
        failed = print_reports(tests, rows, reason_body(), required=required)
        return int(failed or any(row["outcome"] not in MUTATION_PASSING for row in rows))
    except (ValueError, OSError, subprocess.SubprocessError, SyntaxError) as error:
        print(json.dumps({"outcome": "INFRA", "message": str(error)}))
        return 2


def require_kills() -> bool:
    mode = os.environ.get("MUTATION_REPORT_MODE", "required")
    if mode not in MUTATION_REPORT_MODES:
        raise ValueError("Unknown mutation-report mode")
    return mode == "required"


if __name__ == "__main__":
    raise SystemExit(main())
