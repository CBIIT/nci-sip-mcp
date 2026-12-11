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
from scripts.validation.mutmut_shards import artifact_name, shard_indices
from scripts.validation.mutmut_verdict import (
    Outcome,
    blocks,
    failure_outcome,
    mutant_owner,
    outcome_of,
    raw_exits,
    unique_fields,
)

# A validated kill rules out a survivor. The report still preserves other domains' failures.
PRECEDENCE: tuple[Outcome, ...] = ("KILLED", "INFRA", "TIMEOUT", "SURVIVED", "NO_TESTS")
type Exits = dict[str, int | None]
type Observed = tuple[int | None, Outcome]
type RawFiles = dict[str, dict[str, dict[str, Observed]]]


@dataclass(frozen=True, slots=True)
class Result:
    file: str
    key: str
    exits: Exits
    leg_outcomes: dict[str, Outcome]
    outcome: Outcome
    blocking: bool


def leg_executed(leg: Path, manifest: dict) -> bool:
    actual = json.loads((leg / "manifest.json").read_text())
    executed = actual.get("executed") if isinstance(actual, dict) else None
    if type(executed) is not bool or actual != {**manifest, "executed": executed}:
        raise ValueError(f"Wrong mutation report identity: {leg}")
    return executed


def classify_evidence(leg: Path, paths: dict[str, Path]) -> dict[str, dict[str, Observed]]:
    routes_path = leg / "clean-routes.json"
    routes = (
        json.loads(routes_path.read_text(), object_pairs_hook=unique_fields)
        if routes_path.is_file()
        else {}
    )
    if not isinstance(routes, dict):
        raise ValueError(f"Invalid clean mutation routes: {routes_path}")
    return {
        name.removesuffix(".meta"): observed_exits(leg, path, routes)
        for name, path in paths.items()
    }


def observed_exits(leg: Path, meta: Path, routes: dict) -> dict[str, Observed]:
    results = {}
    for key, code in raw_exits(meta).items():
        nodes = routes.get(mutant_owner(key), [])
        if not isinstance(nodes, list) or any(not isinstance(node, str) for node in nodes):
            raise ValueError(f"Invalid clean mutation route: {key}")
        outcome = (
            failure_outcome(leg / "failures", key, set(nodes), code)
            if code in (1, 2, 3, 4) and code is not None
            else outcome_of(code)
        )
        results[key] = (code, outcome)
    return results


def read_leg(leg: Path, manifest: dict, files: set[str]) -> dict[str, dict[str, Observed]] | None:
    executed = leg_executed(leg, manifest)
    raw = leg / "raw"
    paths = {path.relative_to(raw).as_posix(): path for path in raw.rglob("*.meta")}
    expected = {file + ".meta" for file in files} if executed else set()
    if paths.keys() != expected:
        raise ValueError(f"Missing or extra mutation source metadata: {leg}")
    return classify_evidence(leg, paths) if executed else None


def read_domains(directory: Path, manifest: dict, package: str, files: list[FileScope]) -> RawFiles:
    published: RawFiles = {}
    expected = {record["file"]: function_owners(PACKAGES[package], record) for record in files}
    for domain in SHARDS:
        identity_fields = manifest | {"package": package, "domain": domain}
        found = read_shards(directory, identity_fields, package, domain, expected)
        if found is not None:
            published[domain] = found
    return published


def read_shards(
    directory: Path, manifest: dict, package: str, domain: str, owners: dict[str, set[str]]
) -> dict[str, dict[str, Observed]] | None:
    indices = shard_indices(package, domain)
    reports = [
        read_leg(
            directory / artifact_name(package, domain, shard),
            manifest | {"shard": shard},
            set(owners),
        )
        for shard in indices
    ]
    return merge_shard_reports(reports, owners, f"{package}/{domain}")


def merge_shard_reports(
    reports: list[dict[str, dict[str, Observed]] | None], owners: dict[str, set[str]], leg: str
) -> dict[str, dict[str, Observed]] | None:
    executed = [report for report in reports if report is not None]
    if not executed:
        return None
    if len(executed) != len(reports):
        raise ValueError(f"Inconsistent execution across mutation shards: {leg}")
    return {
        file: complete_union(file, [report[file] for report in executed], touched)
        for file, touched in owners.items()
    }


def complete_union(
    file: str, reports: list[dict[str, Observed]], touched: set[str]
) -> dict[str, Observed]:
    if len(reports) == 1:
        return reports[0]
    rows = union_shards(file, reports)
    for key, (code, _) in rows.items():
        if code is None and mutant_owner(key) in touched:
            raise ValueError(f"Missing mutation verdict across shards: {key}")
    return rows


def union_shards(file: str, reports: list[dict[str, Observed]]) -> dict[str, Observed]:
    catalogue = reports[0]
    if any(shard.keys() != catalogue.keys() for shard in reports):
        raise ValueError(f"Mutant catalogue differs across shards for {file}")
    observed: dict[str, Observed] = {}
    for report in reports:
        for key, result in report.items():
            if result[0] is None:
                continue
            if key in observed:
                raise ValueError(f"Duplicate mutation verdict across shards: {key}")
            observed[key] = result
    # Keep the whole catalogue for cross-domain identity checks.
    return catalogue | observed


def result_for(
    file: str, key: str, by_domain: dict[str, dict[str, Observed]], touched: set[str]
) -> Result:
    exits = {domain: values[key][0] for domain, values in by_domain.items()}
    leg_outcomes: dict[str, Outcome] = {
        domain: values[key][1] for domain, values in by_domain.items()
    }
    for outcome in PRECEDENCE:
        if outcome in leg_outcomes.values():
            blocking = blocks(outcome, touched_function=mutant_owner(key) in touched)
            return Result(file, key, exits, leg_outcomes, outcome, blocking)
    raise ValueError(f"Missing outcomes for {key}")


def matching_keys(
    file: str, by_domain: dict[str, dict[str, Observed]], touched: set[str]
) -> list[str]:
    keys = next(iter(by_domain.values())).keys()
    if any(exits.keys() != keys for exits in by_domain.values()):
        raise ValueError(f"Mutant catalogue differs across domains for {file}")
    # Mutmut generates the whole file's metadata before applying the function filters.
    # Only an unexecuted key outside the touched scope can legitimately have no result.
    return [
        key
        for key in sorted(keys)
        if mutant_owner(key) in touched
        or any(exits[key][0] is not None for exits in by_domain.values())
    ]


def file_results(package: Path, record: FileScope, raw: RawFiles) -> list[Result]:
    file = record["file"]
    touched = function_owners(package, record)
    if not raw:
        return [Result(file, key, {}, {}, "NO_TESTS", True) for key in sorted(touched)]
    by_domain = {domain: files[file] for domain, files in raw.items()}
    return [
        result_for(file, key, by_domain, touched) for key in matching_keys(file, by_domain, touched)
    ]


def function_owners(package: Path, record: FileScope) -> set[str]:
    return {function_key(record["file"], package, name) for name in record["functions"]}


def require_shards(directory: Path) -> None:
    expected = {
        artifact_name(package, domain, shard)
        for package in PACKAGES
        for domain in SHARDS
        for shard in shard_indices(package, domain)
    }
    if {path.name for path in directory.iterdir()} != expected:
        raise ValueError("Missing or extra mutation domain reports")


def collect_packages(directory: Path, manifest: dict, selected: list[FileScope]) -> list[Result]:
    require_shards(directory)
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
    if any(record["functions"] for record in scope["files"]):
        manifest = {**tree, "base": scope["base"], "version": MUTMUT_VERSION}
        return collect_packages(directory, manifest, scope["files"])
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("Unexpected mutation reports for an empty scope")
    return []


def leg_counts(results: list[Result]) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for row in results:
        package = "acceptance" if row.file.startswith("acceptance/src/") else "core"
        for domain, outcome in row.leg_outcomes.items():
            leg = counts.setdefault(f"{package}/{domain}", {"INFRA": 0, "TIMEOUT": 0})
            if outcome in leg:
                leg[outcome] += 1
    return counts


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
                **({"leg_counts": leg_counts(results)} if results else {}),
            }
        )
    )
    return int(blocking > 0)


if __name__ == "__main__":
    raise SystemExit(main())
