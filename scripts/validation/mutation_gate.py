"""Deterministic changed-site mutation gate. JSON lines retain every outcome and kill owner."""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import traceback
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from scripts.operator_files import write_json
from scripts.processes import exit_on_sigterm
from scripts.validation.mutation_coverage import context_tests
from scripts.validation.mutation_run import (
    baseline,
    environment,
    program,
    run_domain,
    selection,
    snapshot,
)
from scripts.validation.mutation_source import (
    Mutant,
    allowlist,
    candidates,
    default_body_spans,
    digest,
    eligible,
    scope,
)
from scripts.validation.mutation_test_report import (
    parse_reasons,
    print_reports,
    reason_body,
    write_catalogue,
)
from scripts.validation.mutation_test_scope import (
    canonical_test,
    changed_selection,
    changed_tests,
    definition_import_routes,
)
from scripts.vocabulary import MUTATION_OUTCOMES as OUTCOMES
from scripts.vocabulary import MUTATION_PASSING

DOMAINS = ("unit", "selftest", "fixture")


class SchedulerError(ValueError):
    """A failed controller, carrying all completed and explicitly missing results."""

    def __init__(self, message: str, rows: list[dict]):
        super().__init__(message)
        self.rows = rows


def execute_job(path: Path, index: int) -> None:
    started = monotonic()
    jobs = json.loads(path.read_text())
    item = jobs["mutants"][index]
    source = jobs["sources"][item["file"]].encode()
    mutant = Mutant(
        **{key: value for key, value in item.items() if key != "selected"},
        before=source[item["start"] : item["end"]].decode(),
    )
    restored = False
    try:
        with snapshot(Path(jobs["root"])) as scratch:
            target = scratch / mutant.file
            original = target.read_bytes()
            try:
                target.write_bytes(
                    original[: mutant.start] + mutant.after.encode() + original[mutant.end :]
                )
                result = measure(
                    scratch,
                    item["selected"],
                    jobs["timeout"],
                    mutated_file=target,
                    changed=set(jobs.get("changed_tests", [])),
                )
            finally:
                target.write_bytes(original)
                if digest(target.read_bytes().hex()) != digest(original.hex()):
                    raise ValueError(f"Scratch restoration failed: {mutant.file}")
                restored = True
    except (OSError, subprocess.SubprocessError) as error:
        result = {"outcome": "INFRA", "message": str(error), "domains": []}
    row = {
        **asdict(mutant),
        **result,
        "fallback_domains": sorted(
            domain for domain, tests in item["selected"].items() if not tests
        ),
        "restored": restored,
        "elapsed_seconds": monotonic() - started,
    }
    write_json(path.parent / f"result-{index}.json", row)


def measurement_confirms_fixture(domain: str, outcome: str) -> bool:
    return domain == "fixture" and outcome in {"KILLED", "SURVIVED"}


def measure(
    scratch: Path,
    selected: dict,
    timeout: float,
    *,
    mutated_file: Path | None = None,
    changed: set[str] | None = None,
) -> dict:
    if changed:
        return measure_changed(scratch, selected, timeout, changed, mutated_file)
    return measure_selected(scratch, selected, timeout, mutated_file)


def measure_selected(
    scratch: Path, selected: dict, timeout: float, mutated_file: Path | None
) -> dict:
    if not selected:
        return {"outcome": "NO_TESTS", "domains": []}
    timings = []
    result = {}
    last_survivor = {}
    confirmation = "unreached"
    for domain, tests in selected.items():
        result, _ = run_domain(scratch, domain, tests, timeout, mutated_file=mutated_file)
        timings.append({key: result[key] for key in ("domain", "outcome", "elapsed_seconds")})
        if measurement_confirms_fixture(domain, result["outcome"]):
            confirmation = "fixture"
        if result["outcome"] == "NO_TESTS":
            continue
        if result["outcome"] != "SURVIVED":
            return terminal_measurement(result, domain, confirmation, timings)
        last_survivor = result
    result = {**result, **last_survivor}
    return {**result, "confirmation": confirmation, "domains": timings}


def changed_routes(selected: dict, changed: set[str]) -> dict[str, list[str]]:
    return {
        domain: owned
        for domain, tests in selected.items()
        if (owned := changed_selection(domain, tests, changed))
    }


def measure_changed(
    scratch: Path,
    selected: dict,
    timeout: float,
    changed: set[str],
    mutated_file: Path | None,
) -> dict:
    timings, kills, first_kill, checks = [], {}, {}, {}
    for domain, tests in changed_routes(selected, changed).items():
        result, _ = run_domain(
            scratch,
            domain,
            tests,
            timeout,
            mutated_file=mutated_file,
            exhaustive=True,
        )
        timings.append({key: result[key] for key in ("domain", "outcome", "elapsed_seconds")})
        checks[domain] = result
        if result["outcome"] == "KILLED":
            first_kill = first_kill or result
            kills[domain] = result.get("kill_nodes", [])
        elif result["outcome"] not in {"SURVIVED", "NO_TESTS"}:
            return changed_terminal(result, first_kill, timings, kills, checks)
    if first_kill:
        return {**first_kill, "domains": timings, "test_kills": kills, "test_results": checks}
    result = measure(scratch, selected, timeout, mutated_file=mutated_file)
    return {
        **result,
        "domains": timings + result.get("domains", []),
        "test_kills": {},
        "test_results": checks,
    }


def changed_terminal(
    result: dict, first_kill: dict, timings: list, kills: dict, checks: dict
) -> dict:
    # A completed native kill remains a kill after an optional later timeout. Infrastructure
    # never becomes success, and every completed test trace remains in the evidence either way.
    chosen = first_kill if result["outcome"] == "TIMEOUT" and first_kill else result
    return {**chosen, "domains": timings, "test_kills": kills, "test_results": checks}


def terminal_measurement(result: dict, domain: str, confirmation: str, timings: list[dict]) -> dict:
    terminal = {**result, "domains": timings}
    if domain == "fixture":
        terminal["confirmation"] = confirmation
    return terminal


def collect(root: Path, selected: dict) -> tuple[list[Mutant], list[dict]]:
    mutants, diagnostics = [], []
    for file, lines in sorted(selected.items()):
        found, rejected = candidates(file, (root / file).read_bytes())
        mutants.extend(
            mutant
            for mutant in found
            if lines is None
            or any(line in lines for line in range(mutant.line, mutant.end_line + 1))
        )
        diagnostics.extend(rejected)
    return mutants, diagnostics


def file_has_changed_test(mapping: dict, file: str, changed: set[str]) -> bool:
    return any(
        canonical_test(domain, node) in changed
        for domain, files in mapping.items()
        for node in context_tests(
            {context for values in files.get(file, {}).values() for context in values}
        )
    )


def covered_scope(mapping: dict, changed: set[str]) -> dict:
    return {
        file: None
        for files in mapping.values()
        for file in files
        if eligible(file) and file_has_changed_test(mapping, file, changed)
    }


def covered_candidates(
    root: Path, mapping: dict, changed: set[str]
) -> tuple[list[Mutant], list[dict]]:
    selected = covered_scope(mapping, changed)
    mutants, diagnostics = collect(root, selected)
    defaults = {file: default_body_spans((root / file).read_bytes()) for file in selected}
    imports = definition_import_routes(root, mutants)
    found = []
    for mutant in mutants:
        routes = mutant_routes(mapping, mutant, defaults, imports)
        if changed_routes(routes, changed):
            found.append(mutant)
    return found, diagnostics


def collect_union(
    root: Path,
    selected: dict,
    mapping: dict | None,
    changed: set[str],
) -> tuple[list[Mutant], list[dict]]:
    mutants, diagnostics = collect(root, selected)
    if not changed or mapping is None:
        return mutants, diagnostics
    covered, rejected = covered_candidates(root, mapping, changed)
    union = {tuple(mutant.key().values()): mutant for mutant in mutants + covered}
    return [union[key] for key in sorted(union)], diagnostics + rejected


def manifest_data(
    root: Path,
    mutants: list[Mutant],
    mapping: dict,
    timeout: float,
    changed: set[str] | frozenset[str] = frozenset(),
) -> dict:
    sources = {
        file: (root / file).read_bytes().decode() for file in sorted({m.file for m in mutants})
    }
    defaults = {file: default_body_spans(source.encode()) for file, source in sources.items()}
    imports = definition_import_routes(root, mutants)
    return {
        "root": str(root),
        "sources": sources,
        "mutants": [manifest_mutant(mutant, mapping, defaults, imports) for mutant in mutants],
        "timeout": timeout,
        **({"changed_tests": sorted(changed)} if changed else {}),
    }


def mutant_routes(mapping: dict, mutant: Mutant, defaults: dict, imports: dict) -> dict:
    routes = selection(
        mapping,
        mutant.file,
        mutant.line,
        mutant.end_line,
        fallback=defaults[mutant.file].get((mutant.start, mutant.end)),
    )
    for domain, modules in imports.get((mutant.file, mutant.start, mutant.end), {}).items():
        # An existing empty route means the whole domain, never narrow that fallback.
        if domain in routes and not routes[domain]:
            continue
        owners = routes.get(domain, [])
        routes[domain] = sorted(
            set(modules) | {node for node in owners if node.split("::", 1)[0] not in modules}
        )
    return routes


def manifest_mutant(mutant: Mutant, mapping: dict, defaults: dict, imports: dict) -> dict:
    record = asdict(mutant)
    del record["before"]  # Controller workers slice the single shared source instead.
    return {**record, "selected": mutant_routes(mapping, mutant, defaults, imports)}


def schedule(root: Path, mutants: list[Mutant], mapping: dict, args) -> list[dict]:
    destination = root / "tmp/mutation-runs"
    destination.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=destination)).resolve()
    print(json.dumps({"outcome": "EVIDENCE", "directory": str(work)}), file=sys.stderr, flush=True)
    data = manifest_data(
        root, mutants, mapping, args.timeout, getattr(args, "changed_tests", frozenset())
    )
    try:
        (work / "scheduler.log").touch()
        status = run_scheduler(root, work, data, args.workers)
        log = (work / "scheduler.log").read_text(errors="replace")
        rows = scheduler_rows(work, mutants, data, log)
        if status != 0 or any(not row["restored"] for row in rows):
            raise SchedulerError(f"Mutant scheduler failed: {log}", rows)
        return rows
    except (
        BaseExceptionGroup,
        KeyboardInterrupt,
        OSError,
        subprocess.SubprocessError,
        ValueError,
    ) as error:
        # Record before reading results: a second diagnostic failure must not erase
        # the original cancellation/cleanup traceback. Never resume this directory.
        diagnostic = traceback.format_exc()
        (work / "traceback.txt").write_text(diagnostic)
        if isinstance(error, SchedulerError):
            raise
        rows = scheduler_rows(work, mutants, data, str(error))
        raise SchedulerError(f"Mutant scheduler failed: {error}", rows) from error


def run_scheduler(root: Path, work: Path, data: dict, workers: int) -> int | None:
    manifest = work / "mutations.json"
    manifest.write_text(json.dumps(data))
    config = work / "pytest.ini"
    config.write_text("[pytest]\n")
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-c",
        str(config),
        "-p",
        "scripts.validation.mutation_probe",
        "--no-cov",
        "-n",
        str(workers),
        str(manifest),
    ]
    env = environment(root, work)
    # A baseline test may invoke this original controller in a nested Python process.
    # Keep its outer call context through xdist startup; run_domain still isolates every
    # scratch-mutated subject from the baseline's coverage configuration and data file.
    env.update(
        {
            key: os.environ[key]
            for key in (
                "COVERAGE_PROCESS_START",
                "COVERAGE_PROCESS_CONFIG",
                "COVERAGE_FILE",
                "MUTATION_COVERAGE_CONTEXT",
            )
            if key in os.environ
        }
    )
    return program(
        command,
        work,
        env,
        data["timeout"] * (len(data["mutants"]) + 2) * 3,
        work / "scheduler.log",
        worker_cleanup=True,
    )


def scheduler_rows(work: Path, mutants: list[Mutant], data: dict, log: str) -> list[dict]:
    rows = []
    for index, mutant in enumerate(mutants):
        result = work / f"result-{index}.json"
        try:
            rows.append(candidate_result(json.loads(result.read_text()), mutant))
            continue
        except FileNotFoundError:
            message = "Controller produced no result for this candidate"
        except ValueError as error:
            message = f"Controller produced invalid evidence for this candidate: {error}"
            # Keep undecodable, truncated and foreign worker evidence byte-for-byte.
            row = incomplete_result(mutant, data["mutants"][index]["selected"], message, log)
            write_json(work / f"result-{index}.infra.json", row)
            rows.append(row)
            continue
        rows.append(incomplete_result(mutant, data["mutants"][index]["selected"], message, log))
        result.write_text(json.dumps(rows[-1]))
    return rows


def candidate_result(row: object, mutant: Mutant) -> dict:
    if not isinstance(row, dict):
        raise ValueError("Result must be a JSON object")
    if any(row.get(name) != value for name, value in asdict(mutant).items()):
        raise ValueError("Result does not match the scheduled candidate")
    if row.get("outcome") not in OUTCOMES:
        raise ValueError("Result has an unknown outcome")
    if not isinstance(row.get("restored"), bool):
        raise ValueError("Result restoration must be a boolean")
    validate_result_metrics(row)
    return row


def validate_result_metrics(row: dict) -> None:
    """Check supplied reporting fields without requiring legacy rows to carry them."""
    validate_result_choices(row)
    if "elapsed_seconds" in row:
        validate_elapsed(row["elapsed_seconds"])
    if "domains" in row:
        if not isinstance(row["domains"], list):
            raise ValueError("Result domains must be a list")
        for timing in row["domains"]:
            validate_domain_timing(timing)
    if "fallback_domains" in row:
        validate_fallback_domains(row["fallback_domains"])


def validate_result_choices(row: dict) -> None:
    for name, choices in (
        ("outcome", OUTCOMES),
        ("domain", DOMAINS),
        ("kind", ("assertion", "error", "import")),
    ):
        if name in row and row[name] not in choices:
            raise ValueError(f"Result has an unknown {name}")


def validate_elapsed(value: object) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("Result elapsed_seconds must be a finite nonnegative number")
    try:
        finite = math.isfinite(value)
    except OverflowError as error:
        raise ValueError("Result elapsed_seconds exceeds reporting range") from error
    if value < 0 or not finite:
        raise ValueError("Result elapsed_seconds must be a finite nonnegative number")


def validate_domain_timing(timing: object) -> None:
    if not isinstance(timing, dict):
        raise ValueError("Result domain timing must be an object")
    if timing.get("domain") not in DOMAINS:
        raise ValueError("Result domain timing has an unknown domain")
    validate_elapsed(timing.get("elapsed_seconds"))
    validate_result_choices(timing)


def validate_fallback_domains(value: object) -> None:
    if not isinstance(value, list):
        raise ValueError("Result fallback_domains must be a list")
    if any(domain not in DOMAINS for domain in value):
        raise ValueError("Result fallback_domains has an unknown domain")
    if len(value) != len(set(value)):
        raise ValueError("Result fallback_domains must not contain duplicates")


def incomplete_result(mutant: Mutant, selected: dict, message: str, log: str) -> dict:
    return {
        **asdict(mutant),
        "outcome": "INFRA",
        "message": message,
        "log": log,
        "restored": False,
        "domains": [],
        "fallback_domains": sorted(name for name, tests in selected.items() if not tests),
    }


def verdict(rows: list[dict], exemptions: list[dict]) -> int:
    failed = False
    for row in sorted(
        rows, key=lambda row: (row["file"], row["line"], row["operator"], row["site"])
    ):
        key = Mutant(**{name: row[name] for name in Mutant.__dataclass_fields__}).key()
        matches = exemption_matches(key, exemptions)
        if row["outcome"] == "SURVIVED" and matches:
            row.update(outcome="ALLOWLISTED", reason=matches[0]["reason"])
        failed |= row["outcome"] not in MUTATION_PASSING
        print(json.dumps(row))
    return int(failed)


def exemption_matches(key: dict, exemptions: list[dict]) -> list[dict]:
    return [
        entry for entry in exemptions if all(entry[name] == value for name, value in key.items())
    ]


def shard_argument(value: str) -> tuple[int, int]:
    try:
        index, count = map(int, value.split("/"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected K/N with 1 <= K <= N") from error
    if not 1 <= index <= count:
        raise argparse.ArgumentTypeError("expected K/N with 1 <= K <= N")
    return index, count


def partition(mutants: list[Mutant], shard: tuple[int, int]) -> list[Mutant]:
    index, count = shard
    return [
        mutant
        for mutant in mutants
        if int(digest(json.dumps(mutant.key(), sort_keys=True)), 16) % count + 1 == index
    ]


def shard_catalogue(mutants: list[Mutant], args) -> list[Mutant]:
    args.catalogue = {}
    if args.shard is None:
        return mutants
    selected = partition(mutants, args.shard)
    index, count = args.shard
    args.catalogue = {
        "shard": f"{index}/{count}",
        "full_mutants": len(mutants),
        "shard_mutants": len(selected),
    }
    print(json.dumps({"outcome": "CATALOGUE", **args.catalogue}))
    return selected


def report_results(rows: list[dict], exemptions: list[dict], args, started: float) -> int:
    status = verdict(rows, exemptions)
    if args.shard is None and getattr(args, "changed_tests", None):
        status |= int(print_reports(args.changed_tests, rows, reason_body()))
    if args.shard is not None and print_summary(rows, args, started):
        return 2
    return status


def print_summary(rows: list[dict], args, started: float) -> bool:
    costs = execution_costs(rows)
    counts = Counter(row["outcome"] for row in rows)
    kinds = Counter(row.get("kind") for row in rows if row["outcome"] == "KILLED")
    print(
        json.dumps(
            {
                "outcome": "SUMMARY",
                **args.catalogue,
                "counts": dict(counts),
                "kill_kinds": {kind: kinds[kind] for kind in ("assertion", "error", "import")},
                "baseline_domains": args.baseline_domains,
                **costs,
                "elapsed_seconds": monotonic() - started,
            }
        )
    )
    if "cost_error" in costs:
        print(json.dumps({"outcome": "INFRA", "message": costs["cost_error"]}))
    return "cost_error" in costs


def execution_costs(rows: list[dict]) -> dict:
    fallbacks = Counter(domain for row in rows for domain in row.get("fallback_domains", []))
    timings: dict[str, list[float]] = {}
    for row in rows:
        for domain in row.get("domains", []):
            timings.setdefault(domain["domain"], []).append(domain["elapsed_seconds"])
    return {
        "fallback_count": sum(bool(row.get("fallback_domains", [])) for row in rows),
        "fallback_domains": dict(fallbacks),
        **runner_costs(timings),
    }


def runner_costs(timings: dict[str, list[float]]) -> dict:
    cost_error = {"cost_error": "Aggregate runner seconds exceeds reporting range"}
    try:
        seconds = {domain: math.fsum(values) for domain, values in timings.items()}
        total = math.fsum(seconds.values())
    except OverflowError:
        return cost_error
    # Candidate admission requires finite nonnegative numbers; fsum raises on finite overflow.
    return {
        "runner_seconds_by_domain": dict(seconds),
        "runner_seconds": total,
        "runner_hours": total / 3600,
    }


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--paths", nargs="+", default=[])
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument(
        "--allowlist", type=Path, default=Path("scripts/validation/mutation-allowlist.yaml")
    )
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--baseline-timeout", type=float, default=1800)
    parser.add_argument("-n", "--workers", type=int, default=1)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--shard", type=shard_argument, metavar="K/N")
    parser.add_argument("--coverage-dir", type=Path)
    parser.add_argument("--catalogue-output", type=Path)
    parser.add_argument(
        "--catalogue-only", action="store_true", help="Count sites without baselines or mutants"
    )
    args = parser.parse_args(argv)
    if min(args.timeout, args.baseline_timeout) <= 0 or args.workers < 1:
        parser.error("timeout and workers must be positive")
    return args


def main(argv: list[str] | None = None) -> int:
    started = monotonic()
    args = _arguments(argv)
    root = args.root.resolve()
    exit_on_sigterm()
    exemptions = []
    try:
        mutants, mapping, exemptions = prepare_catalogue(root, args)
        mutants = shard_catalogue(mutants, args)
        if (result := catalogue_response(mutants, mapping, args)) is not None:
            return result
        random.Random(args.seed).shuffle(mutants)  # noqa: S311 - reproducible scheduling
        mapping = resolve_coverage(root, mapping, args)
        return report_results(schedule(root, mutants, mapping, args), exemptions, args, started)
    except SchedulerError as error:
        report_results(error.rows, exemptions, args, started)
        print(json.dumps({"outcome": "INFRA", "message": str(error)}))
        return 2
    except (ValueError, OSError, subprocess.SubprocessError, SyntaxError) as error:
        print(json.dumps(infra_record(error)))
        traceback.print_exception(error)
        return 2


def infra_record(error: Exception) -> dict:
    filename = getattr(error, "filename", None)
    return {
        "outcome": "INFRA",
        "message": str(error),
        "type": type(error).__name__,
        **({"filename": filename} if filename is not None else {}),
    }


def prepare_catalogue(root: Path, args) -> tuple[list[Mutant], dict | None, list[dict]]:
    mapping = imported_coverage(root, args.coverage_dir)
    exemptions = allowlist(root, root / args.allowlist)
    args.changed_tests = changed_tests(root, args.base, args.head) if not args.paths else set()
    validate_reason_scope(args.changed_tests)
    args.baseline_domains = []
    mapping = test_coverage(root, mapping, args)
    mutants, diagnostics = collect_union(
        root,
        scope(root, args.paths, args.base, args.head),
        mapping,
        args.changed_tests,
    )
    for row in diagnostics:
        print(json.dumps(row), file=sys.stderr if args.catalogue_only else sys.stdout)
    freeze_catalogue(root, mutants, mapping, args)
    return mutants, mapping, exemptions


def validate_reason_scope(changed: set[str]) -> None:
    reasons = parse_reasons(reason_body())
    if set(reasons) - changed:
        raise ValueError("A mutation-test reason does not name an added or changed test")


def test_coverage(root: Path, mapping: dict | None, args) -> dict | None:
    if args.changed_tests and not args.catalogue_only:
        return resolve_coverage(root, mapping, args)
    return mapping


def freeze_catalogue(root: Path, mutants: list[Mutant], mapping: dict | None, args) -> None:
    if not args.catalogue_output:
        return
    if args.changed_tests and mapping is None:
        raise ValueError("Resolve changed-test coverage before freezing its catalogue")
    write_catalogue(root, args.catalogue_output, args.changed_tests, mutants)


def catalogue_response(mutants: list[Mutant], mapping: dict | None, args) -> int | None:
    if mutants and not args.catalogue_only:
        return None
    print(
        json.dumps(
            {
                "outcome": "CATALOGUE" if mutants or args.changed_tests else "EMPTY",
                "mutants": len(mutants),
                **args.catalogue,
                **test_catalogue_fields(args, mapping),
            }
        )
    )
    return int(
        not args.catalogue_only
        and args.shard is None
        and print_reports(args.changed_tests, [], reason_body())
    )


def test_catalogue_fields(args, mapping: dict | None) -> dict:
    if not args.changed_tests:
        return {}
    return {"tests": len(args.changed_tests), "coverage_required": mapping is None}


def imported_coverage(root: Path, directory: Path | None) -> dict | None:
    if directory is None:
        return None
    from scripts.validation.mutation_coverage import load  # noqa: PLC0415 - optional CI input

    return load(root, directory)


def resolve_coverage(root: Path, mapping: dict | None, args) -> dict:
    if mapping is not None:
        return mapping
    return baseline(root, args.baseline_timeout, timings=args.baseline_domains)


if __name__ == "__main__":
    sys.exit(main())
