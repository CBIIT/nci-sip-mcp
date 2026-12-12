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
from typing import Literal

import tomli_w
from scripts.operator_files import write_json
from scripts.processes import exit_on_sigterm, stop
from scripts.validation.mutation_source import eligible, git

PACKAGES = {"unit": Path("."), "selftest": Path("acceptance")}
SUITES = {"unit": "tests", "selftest": "selftests"}
RUN_SECONDS = 35 * 60  # leave time for setup and evidence upload in the Actions job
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
            return process.wait(timeout=RUN_SECONDS if args[0] == "run" else 30)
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
    # Keep an actual checkout layout (and cwd) for each suite; stock Mutmut fills its src tree.
    shutil.copytree(
        clone,
        mirror,
        symlinks=True,
        ignore=lambda directory, _: ["src"] if Path(directory) == project else [],
    )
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


def collect(work: Workspace, evidence: Path, patterns: list[str]) -> tuple[Status, dict[str, int]]:
    mutmut = Path(sys.executable).with_name("mutmut")
    log, results = evidence / "run.log", evidence / "results.txt"
    try:
        run_exit = run_stock(
            mutmut, work.project, work.env, log, "run", "--max-children", "2", *patterns
        )
        results_exit = run_stock(
            mutmut, work.project, work.env, results, "results", "--all", "true"
        )
    except subprocess.TimeoutExpired:
        return "INCOMPLETE", {}
    finally:
        raw_files = retain_raw(work.mirror, evidence)
    stock = results.read_text(errors="replace")
    status = observation(
        run_exit,
        results_exit,
        log.read_text(errors="replace"),
        stock,
        patterns,
    )
    if status == "COMPLETE":
        status = raw_status(raw_files, patterns)
    return status, dict(Counter(read_stock_results(stock, patterns).values()))


def retain_raw(mirror: Path, evidence: Path) -> list[Path]:
    files = []
    for path in (mirror / "src").rglob("*.py.meta"):
        relative = path.relative_to(mirror)
        destination = evidence / "raw" / relative
        destination.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path, destination)
        files.append(destination)
    return files


def stock_internal_error(path: Path, patterns: list[str]) -> bool:
    exits = json.loads(path.read_text())["exit_code_by_key"]
    return any(
        raw == PYTEST_INTERNAL_ERROR and any(fnmatchcase(key, pattern) for pattern in patterns)
        for key, raw in exits.items()
    )


def raw_status(files: list[Path], patterns: list[str]) -> Status:
    if not files:
        return "INCOMPLETE"
    try:
        internal_error = any(stock_internal_error(path, patterns) for path in files)
    except ValueError, KeyError, TypeError, AttributeError:
        return "INCOMPLETE"
    # Stock Mutmut labels pytest's internal error (exit 3) as killed. Keep the
    # stock record while reporting the runner fault to the reviewer.
    return "RUNNER_FAILED" if internal_error else "COMPLETE"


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
                status, counts = collect(workspace, evidence, patterns)
                report.update(status=status, stock_counts=counts)
    except KeyboardInterrupt:
        report.update(status="INCOMPLETE", reason="interrupted")
    except (
        OSError,
        ValueError,
        KeyError,
        SyntaxError,
        PackageNotFoundError,
        subprocess.CalledProcessError,
    ) as error:
        report.update(status="RUNNER_FAILED", reason=str(error))
    write_json(evidence / "summary.json", report)
    summary = f"Mutation advisory ({args.domain}): {report['status']}"
    print(summary)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary_path).open("a") as stream:
            stream.write(
                f"## {summary}\n\n"
                f"Stock outcome counts: {report.get('stock_counts', {})}\n\n"
                "See the retained advisory artifact for scope, stock results and raw exits.\n"
            )
    return int(report["status"] not in {"NO_SCOPE", "COMPLETE"})


if __name__ == "__main__":
    sys.exit(main())
