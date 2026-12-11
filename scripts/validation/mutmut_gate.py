"""Require all Mutmut domain reports and classify their retained raw exits."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from scripts.validation.mutation_coverage import SHARDS, identity
from scripts.validation.mutmut_bridge import MUTMUT_VERSION, function_key
from scripts.validation.mutmut_run import PACKAGES, files_in_package
from scripts.validation.mutmut_scope import FileScope, function_scope
from scripts.validation.mutmut_verdict import Outcome, blocks, mutant_owner, outcome_of, raw_exits

# Every raw exit remains in the report. An infrastructure error or timeout cannot be
# hidden by a kill in a different domain. Otherwise a single observed kill is sufficient.
PRECEDENCE: tuple[Outcome, ...] = ("INFRA", "TIMEOUT", "KILLED", "SURVIVED", "NO_TESTS")
type Exits = dict[str, int | None]
type RawFiles = dict[str, dict[str, Exits]]


@dataclass(frozen=True, slots=True)
class Result:
    file: str
    key: str
    exits: Exits
    outcome: Outcome
    blocking: bool


def leg_executed(leg: Path, manifest: dict) -> bool:
    actual = json.loads((leg / "manifest.json").read_text())
    executed = actual.get("executed") if isinstance(actual, dict) else None
    if type(executed) is not bool or actual != {**manifest, "executed": executed}:
        raise ValueError(f"Wrong mutation report identity: {leg}")
    return executed


def read_leg(leg: Path, manifest: dict, files: set[str]) -> dict[str, Exits] | None:
    executed = leg_executed(leg, manifest)
    raw = leg / "raw"
    paths = {path.relative_to(raw).as_posix(): path for path in raw.rglob("*.meta")}
    expected = {file + ".meta" for file in files} if executed else set()
    if paths.keys() != expected:
        raise ValueError(f"Missing or extra mutation source metadata: {leg}")
    return (
        {name.removesuffix(".meta"): raw_exits(path) for name, path in paths.items()}
        if executed
        else None
    )


def read_domains(directory: Path, manifest: dict, package: str, files: list[FileScope]) -> RawFiles:
    published: RawFiles = {}
    expected = {record["file"] for record in files}
    for domain in SHARDS:
        identity_fields = manifest | {"package": package, "domain": domain}
        found = read_leg(directory / f"mutmut-leg-{package}-{domain}", identity_fields, expected)
        if found is not None:
            published[domain] = found
    return published


def result_for(file: str, key: str, by_domain: dict[str, Exits], touched: set[str]) -> Result:
    exits = {domain: values[key] for domain, values in by_domain.items()}
    present = {outcome_of(code) for code in exits.values()}
    for outcome in PRECEDENCE:
        if outcome in present:
            blocking = blocks(
                outcome, changed_file=True, touched_function=mutant_owner(key) in touched
            )
            return Result(file, key, exits, outcome, blocking)
    raise ValueError(f"Missing outcomes for {key}")


def matching_keys(file: str, by_domain: dict[str, Exits]) -> list[str]:
    keys = next(iter(by_domain.values())).keys()
    if any(exits.keys() != keys for exits in by_domain.values()):
        raise ValueError(f"Mutant catalogue differs across domains for {file}")
    return sorted(keys)


def file_results(package: Path, record: FileScope, raw: RawFiles) -> list[Result]:
    file = record["file"]
    touched = {function_key(file, package, function) for function in record["functions"]}
    if not raw:
        return [Result(file, key, {}, "NO_TESTS", True) for key in sorted(touched)]
    by_domain = {domain: files[file] for domain, files in raw.items()}
    return [result_for(file, key, by_domain, touched) for key in matching_keys(file, by_domain)]


def collect_packages(directory: Path, manifest: dict, selected: list[FileScope]) -> list[Result]:
    expected = {f"mutmut-leg-{package}-{domain}" for package in PACKAGES for domain in SHARDS}
    if {path.name for path in directory.iterdir()} != expected:
        raise ValueError("Missing or extra mutation domain reports")
    results = []
    for package, project in PACKAGES.items():
        files = files_in_package(selected, project)
        raw = read_domains(directory, manifest, package, files)
        for record in files:
            results.extend(file_results(project, record, raw))
    return results


def collect(directory: Path, root: Path, base: str, head: str) -> list[Result]:
    scope = function_scope(root, base, head)
    tree = identity(root)
    if scope["head"] != tree["sha"]:
        raise ValueError("The checkout must match the requested mutation head")
    if scope["files"]:
        manifest = {**tree, "base": scope["base"], "version": MUTMUT_VERSION}
        return collect_packages(directory, manifest, scope["files"])
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("Unexpected mutation reports for an empty scope")
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--results", type=Path, required=True)
    args = parser.parse_args()
    try:
        results = collect(args.results, Path.cwd(), args.base, args.head)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"outcome": "INFRA", "message": str(error)}))
        return 2
    for row in results:
        print(json.dumps(asdict(row)))
    blocking = sum(row.blocking for row in results)
    print(
        json.dumps(
            {
                "outcome": "SUMMARY" if results else "EMPTY",
                "counts": Counter(row.outcome for row in results),
                "blocking": blocking,
            }
        )
    )
    return int(blocking > 0)


if __name__ == "__main__":
    raise SystemExit(main())
