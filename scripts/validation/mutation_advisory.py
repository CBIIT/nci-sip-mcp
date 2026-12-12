"""Run stock Mutmut on changed functions and retain advisory execution evidence."""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from fnmatch import fnmatchcase
from glob import escape
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, TypedDict, get_args

import tomli_w
from scripts.operator_files import write_json
from scripts.processes import exit_on_sigterm, stop
from scripts.validation.mutation_source import eligible, git

PACKAGES = {"unit": Path("."), "selftest": Path("acceptance")}
SUITES = {"unit": "tests", "selftest": "selftests"}
RUN_SECONDS = 35 * 60  # leave time for setup and evidence upload in the Actions job
RESULTS_SECONDS = 30
PYTEST_INTERNAL_ERROR = 3
BASELINE_ERRORS = (
    "Failed to run clean test",
    "failed to collect stats",
    "FAILED: Unable to force test failures",
)
INCOMPLETE_MESSAGES = (
    "selected tests do not cover any code",
    "Filtered for specific mutants, but nothing matches",
)
type Function = ast.FunctionDef | ast.AsyncFunctionDef
type Status = Literal["NO_SCOPE", "COMPLETE", "INCOMPLETE", "BASELINE_FAILED", "RUNNER_FAILED"]


class Collection(TypedDict):
    status: Status
    incomplete: bool
    pytest_internal_errors: list[str]
    timeouts: dict[str, float]
    stock_counts: dict[str, int]


def definitions(nodes: list[ast.stmt], prefix: str = "") -> Iterator[tuple[str, Function]]:
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node
        elif isinstance(node, ast.ClassDef) and not prefix:
            yield from definitions(node.body, node.name + ".")


def function_ranges(source: str) -> dict[str, range]:
    return {
        name: range(
            min((node.lineno, *(item.lineno for item in node.decorator_list))),
            (node.end_lineno or node.lineno) + 1,
        )
        for name, node in definitions(ast.parse(source).body)
    }


def owners(functions: dict[str, range], changes: list[range]) -> set[str]:
    return {
        name
        for name, lines in functions.items()
        if any(lines.start < change.stop and change.start < lines.stop for change in changes)
    }


def changed_owners(before: str, after: str) -> set[str]:
    diff = SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    old, new = [], []
    for tag, start, end, new_start, new_end in diff.get_opcodes():
        if tag == "equal":
            continue
        if start < end:
            old.append(range(start + 1, end + 1))
        if new_start < new_end:
            new.append(range(new_start + 1, new_end + 1))
    current = function_ranges(after)
    return (owners(function_ranges(before), old) | owners(current, new)) & current.keys()


def target_functions(root: Path, base: str, head: str, package: Path) -> dict[str, list[str]]:
    source = (package / "src").as_posix()
    changed = git(root, "diff", "--name-status", "-z", "--no-renames", base, head, "--", source)
    columns = changed.removesuffix("\0").split("\0") if changed else []
    targets = {}
    for kind, file in zip(columns[::2], columns[1::2], strict=True):
        if kind == "D" or not eligible(file):
            continue
        after = git(root, "show", f"{head}:{file}")
        before = "" if kind == "A" else git(root, "show", f"{base}:{file}")
        if names := changed_owners(before, after):
            targets[Path(file).relative_to(package).as_posix()] = sorted(names)
    return targets


def mutant_patterns(targets: dict[str, list[str]]) -> list[str]:
    patterns = []
    for file, names in targets.items():
        module = module_name(file)
        for name in names:
            owner = "xǁ" + name.replace(".", "ǁ") if "." in name else "x_" + name
            patterns.append(f"{module}.{owner}__mutmut_*")
    return patterns


def module_name(file: str) -> str:
    return file.removeprefix("src/").removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def run_stock(mutmut: Path, project: Path, env: dict[str, str], log: Path, *args: str) -> int:
    with (
        log.open("wb") as stream,
        subprocess.Popen(  # noqa: S603 - pinned executable; no shell, fixed arguments and function globs
            [mutmut, *args],
            cwd=project,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process,
    ):
        try:
            return process.wait(timeout=RUN_SECONDS if args[0] == "run" else RESULTS_SECONDS)
        except KeyboardInterrupt, subprocess.TimeoutExpired:
            stop(process, group=True)
            raise


def read_stock_results(results: str, patterns: list[str]) -> dict[str, str]:
    matched = {}
    for line in results.splitlines():
        key, separator, status = line.strip().partition(": ")
        if separator and any(fnmatchcase(key, pattern) for pattern in patterns):
            matched[key] = status
    return matched


def observation(
    run_exit: int, results_exit: int, log: str, results: str, patterns: list[str]
) -> Status:
    if run_exit == 0:
        return (
            "RUNNER_FAILED"
            if results_exit
            else evidence_status(read_stock_results(results, patterns), patterns)
        )
    if any(message in log for message in BASELINE_ERRORS):
        return "BASELINE_FAILED"
    if any(message in log for message in INCOMPLETE_MESSAGES):
        return "INCOMPLETE"
    return "RUNNER_FAILED"


def evidence_status(matched: dict[str, str], patterns: list[str]) -> Status:
    missing = any(not any(fnmatchcase(key, pattern) for key in matched) for pattern in patterns)
    return "INCOMPLETE" if missing or set(matched.values()) - {"killed", "survived"} else "COMPLETE"


@dataclass(frozen=True, slots=True)
class Workspace:
    project: Path
    mirror: Path
    env: dict[str, str]


def prepare(
    root: Path, head: str, domain: str, scratch: Path, targets: dict[str, list[str]]
) -> Workspace:
    package = PACKAGES[domain]
    clone, mirror = scratch / "clean", scratch / "mutants"
    git(root, "clone", "--quiet", "--shared", "--no-checkout", str(root), str(clone))
    git(clone, "checkout", "--quiet", "--detach", head)
    project = clone / package
    # Copy src before Python starts: it caches misses for PYTHONPATH directories
    # that do not yet exist. Mutmut rewrites the selected files in this mirror.
    shutil.copytree(clone, mirror, symlinks=True)
    mutants = mirror / package
    configuration = tomli_w.dumps(
        {
            "tool": {
                "mutmut": {
                    "source_paths": ["src"],
                    "mutants_dir": str(mutants),
                    "also_copy": [],
                    "only_mutate": [escape(file) for file in targets],
                    "use_git_change_detection": False,
                    "process_isolation": "forkserver",
                    "forkserver_warmup": "none",
                    "pytest_add_cli_args_test_selection": [SUITES[domain]],
                    "pytest_add_cli_args": ["-n", "0", "--no-cov", "-p", "no:rerunfailures"],
                }
            }
        }
    )
    with (project / "pyproject.toml").open("a") as stream:
        stream.write("\n" + configuration)
    paths = dict.fromkeys((mutants / "src", mirror / "src", mirror / "acceptance/src", mirror))
    env = dict(os.environ) | {"PYTHONPATH": os.pathsep.join(map(str, paths)), "PYTEST_ADDOPTS": ""}
    env.pop("SELFTEST_SHARD", None)
    return Workspace(project, mutants, env)


def stock_phase(work: Workspace, log: Path, *args: str) -> tuple[int, float | None]:
    mutmut = Path(sys.executable).with_name("mutmut")
    try:
        return run_stock(mutmut, work.project, work.env, log, *args), None
    except subprocess.TimeoutExpired as error:
        return 1, error.timeout


def collect(work: Workspace, evidence: Path, patterns: list[str]) -> Collection:
    log, results = evidence / "run.log", evidence / "results.txt"
    try:
        run_exit, run_timeout = stock_phase(work, log, "run", "--max-children", "2", *patterns)
        results_exit, results_timeout = stock_phase(work, results, "results", "--all", "true")
    finally:
        raw_files = retain_raw(work.mirror, evidence)
    timeouts = {
        phase: seconds
        for phase, seconds in (("run", run_timeout), ("results", results_timeout))
        if seconds is not None
    }
    # Stock prints one newline-terminated row per observation. Retain the file as-is,
    # but never count a row whose write was interrupted.
    stock = results.read_text(errors="replace").rpartition("\n")[0]
    matched = read_stock_results(stock, patterns)
    stock_counts = dict(Counter(matched.values()))
    status: Status = (
        "INCOMPLETE"
        if timeouts
        else observation(run_exit, results_exit, log.read_text(errors="replace"), stock, patterns)
    )
    raw_incomplete, errors = raw_findings(raw_files, patterns)
    incomplete = any(
        (raw_incomplete, status == "INCOMPLETE", evidence_status(matched, patterns) == "INCOMPLETE")
    )
    if status == "COMPLETE" and incomplete:
        status = "INCOMPLETE"
    return Collection(
        status="RUNNER_FAILED" if errors else status,
        incomplete=incomplete,
        pytest_internal_errors=errors,
        timeouts=timeouts,
        stock_counts=stock_counts,
    )


def retain_raw(mirror: Path, evidence: Path) -> list[Path]:
    files = []
    for path in (mirror / "src").rglob("*.py.meta"):
        relative = path.relative_to(mirror)
        destination = evidence / "raw" / relative
        destination.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path, destination)
        files.append(destination)
    return files


def stock_internal_errors(path: Path, patterns: list[str]) -> set[str]:
    exits = json.loads(path.read_text())["exit_code_by_key"]
    return {
        key
        for key, raw in exits.items()
        if raw == PYTEST_INTERNAL_ERROR and any(fnmatchcase(key, pattern) for pattern in patterns)
    }


def raw_findings(files: list[Path], patterns: list[str]) -> tuple[bool, list[str]]:
    incomplete = not files
    errors = set()
    # Stock Mutmut labels pytest's internal error (exit 3) as killed. Keep the
    # stock record while reporting the runner fault to the reviewer.
    for path in files:
        try:
            errors.update(stock_internal_errors(path, patterns))
        except ValueError, KeyError, TypeError, AttributeError:
            incomplete = True
    return incomplete, sorted(errors)


def show_report(domain: str, report: dict[str, object]) -> None:
    summary = f"Mutation advisory ({domain}): {report['status']}"
    fields = (
        ("reason", "Reason"),
        ("incomplete", "Incomplete evidence"),
        ("timeouts", "Command timeouts (seconds)"),
        ("pytest_internal_errors", "Pytest internal error keys"),
        ("stock_counts", "Stock outcome counts"),
    )
    details = "\n\n".join(f"{label}: {report[key]}" for key, label in fields if key in report)
    if details:
        summary += f"\n\n{details}"
    print(summary)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary_path).open("a") as stream:
            stream.write(
                f"## {summary}\n\n"
                "See the retained advisory artifact for scope, stock results and raw exits.\n"
            )


def report_exit(domain: str, path: Path, *, setup_failed: bool) -> int:
    try:
        report: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"Cannot read mutation advisory report {path}: {error}", file=sys.stderr)
        return 1
    if not isinstance(report, dict) or report.get("status") not in get_args(Status.__value__):
        print(f"Missing or unrecognized mutation advisory status in {path}", file=sys.stderr)
        return 1
    show_report(domain, report)
    if not setup_failed:
        print(f"::warning::Mutation advisory ({domain}): {report['status']}")
    return int(setup_failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--domain", required=True, choices=PACKAGES)
    parser.add_argument("--evidence", required=True, type=Path)
    args = parser.parse_args()
    root = Path.cwd()
    evidence = args.evidence.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    exit_on_sigterm()
    report: dict[str, object] = {"base": args.base, "head": args.head, "domain": args.domain}
    setup_failed = False
    try:
        report["mutmut"] = version("mutmut")
        base = git(
            root, "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}"
        ).strip()
        head = git(
            root, "rev-parse", "--verify", "--end-of-options", f"{args.head}^{{commit}}"
        ).strip()
        report.update(base=git(root, "merge-base", base, head).strip(), head=head)
        targets = target_functions(root, str(report["base"]), head, PACKAGES[args.domain])
        patterns = mutant_patterns(targets)
        report.update(targets=targets, patterns=patterns, status="NO_SCOPE")
        if patterns:
            with TemporaryDirectory(prefix="mutation-advisory-") as temporary:
                workspace = prepare(root, head, args.domain, Path(temporary), targets)
                report.update(collect(workspace, evidence, patterns))
    except KeyboardInterrupt:
        report.update(status="INCOMPLETE", incomplete=True, reason="interrupted")
    except (
        OSError,
        ValueError,
        KeyError,
        SyntaxError,
        PackageNotFoundError,
        subprocess.CalledProcessError,
    ) as error:
        # A Git, package, or evidence error is distinct from a collected tool result.
        setup_failed = True
        report.update(status="RUNNER_FAILED", reason=str(error))
    path = evidence / "summary.json"
    write_json(path, report)
    return report_exit(args.domain, path, setup_failed=setup_failed)


if __name__ == "__main__":
    sys.exit(main())
