"""Run stock Mutmut on changed functions and retain advisory execution evidence.

For scoped runs, report every configured exact node and reason. A list
of uncollected IDs comes from complete suite collection: an empty list means
all configured IDs were collected; null means there was no complete collection.
See #997 and #817 for self-test coverage debt and #1051 for the unit ratchet.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from fnmatch import fnmatchcase
from glob import escape
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict, get_args

import tomli_w
from scripts.operator_files import write_json
from scripts.processes import exit_on_sigterm, stop
from scripts.validation.mutation_source import eligible, git

if TYPE_CHECKING:
    import pytest

PACKAGES = {"unit": Path("."), "selftest": Path("acceptance")}
SUITES = {"unit": "tests", "selftest": "selftests"}
DESELECTION_COLLECTION = "advisory-deselection-collection.json"
RECHECK_DESELECTIONS = (
    "Re-run the full self-test enumeration without -x after any Mutmut version change."
)
FURNISHED_CHILD = (
    f"Stock Mutmut trampolines fail furnished-child source attestation. {RECHECK_DESELECTIONS}"
)
FRAME_ATTRIBUTION = (
    f"Stock Mutmut changes the frame names used for diagnostic attribution. {RECHECK_DESELECTIONS}"
)
LINE_MONITORING = (
    "Stock Mutmut trampolines cannot emit the source-line monitoring events. "
    + RECHECK_DESELECTIONS
)
# Only nodes demonstrated incompatible with stock-generated originals (#997).
SELFTEST_DESELECTION_REASONS = {
    f"selftests/{file}::{name}": reason
    for reason, file, names in (
        (
            FURNISHED_CHILD,
            "test_native_controlled.py",
            (
                "test_native_serial_node_shares_controller_release_and_budget[None]",
                "test_native_serial_node_shares_controller_release_and_budget[3]",
                "test_native_publication_failure_keeps_an_incomplete_or_prior_report[final]",
                "test_native_cleanup_failure_keeps_the_passing_case_and_marks_the_run_failed",
                "test_native_ordinary_case_failure_is_a_completed_inspectable_run",
                "test_sessionfinish_failure_preserves_failed_report_after_passing_native_item",
                "test_native_handoff_refuses_before_operational_imports[furnished]",
            ),
        ),
        (
            FRAME_ATTRIBUTION,
            "test_recorder_evidence.py",
            ("test_recorder_junit_distinguishes_refusals_without_private_data",),
        ),
        (
            FRAME_ATTRIBUTION,
            "test_request_budget.py",
            ("test_reader_refused_at_its_first_read_records_the_identity_stage",),
        ),
        (
            FRAME_ATTRIBUTION,
            "test_request_failure_capture.py",
            (
                "test_stale_refusal_persists_its_origin_and_keeps_admission_closed",
                "test_busy_refusal_names_the_observed_transaction_holder",
                "test_null_counter_reports_the_explicit_storage_refusal",
                "test_missing_lease_reports_the_explicit_storage_refusal",
                "test_null_heartbeat_reports_the_explicit_storage_refusal",
                "test_origin_keeps_a_caught_helper_location_without_self",
                "test_observer_failure_keeps_its_supervision_origin",
                "test_unreadable_clock_keeps_its_caught_origin",
            ),
        ),
        (
            LINE_MONITORING,
            "test_request_supervision.py",
            (
                "test_competing_local_failure_keeps_first_completed_latch",
                "test_competing_failure_writes_the_detail_of_the_first_latched_cause",
            ),
        ),
        (
            FRAME_ATTRIBUTION,
            "test_request_transport_bodies.py",
            (
                (
                    "test_expected_cleanup_preserves_policy_reason_and_retirement"
                    "[release-64-accounting-None-1-None]"
                ),
            ),
        ),
    )
    for name in names
}
DESELECTION_REASONS = {
    "unit": {
        "tests/test_typing_conventions.py::TypingConventionsTest::"
        "test_each_package_matches_its_exact_recorded_escape_counts": (
            "Stock Mutmut adds generated typing escapes; "
            "the ratchet measures clean repository source."
        ),
    },
    "selftest": SELFTEST_DESELECTION_REASONS,
}
RUN_SECONDS = 35 * 60  # leave time for setup and evidence upload in the Actions job
# Experimental ceiling after the matched Ubuntu run hit the cap in stats (#1010).
# Use the matched dispatch's phase evidence before reconsidering the limit.
MANUAL_SELFTEST_RUN_SECONDS = 90 * 60
RESULTS_SECONDS = 30
PYTEST_INTERNAL_ERROR = 3
TERMINAL_STOCK_VERDICTS = {0: "survived", 1: "killed", PYTEST_INTERNAL_ERROR: "killed"}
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
    zero_key_patterns: NotRequired[list[str]]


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


def run_stock(
    mutmut: Path, project: Path, env: dict[str, str], log: Path, *args: str, timeout: int
) -> int:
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
            return process.wait(timeout=timeout)
        except KeyboardInterrupt, subprocess.TimeoutExpired:
            stop(process, group=True)
            raise


def read_stock_results(results: str, patterns: list[str]) -> dict[str, str]:
    matched = {}
    for line in results.splitlines():
        key, separator, status = line.strip().partition(": ")
        if separator and in_scope(key, patterns):
            matched[key] = status
    return matched


def in_scope(key: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(key, pattern) for pattern in patterns)


def observation(
    run_exit: int, results_exit: int, log: Path, *, incomplete: bool, timed_out: bool
) -> Status:
    if timed_out:
        return "INCOMPLETE"
    if run_exit:
        return failed_run_status(log.read_text(errors="replace"))
    if results_exit:
        return "RUNNER_FAILED"
    return "INCOMPLETE" if incomplete else "COMPLETE"


def failed_run_status(log: str) -> Status:
    if any(message in log for message in BASELINE_ERRORS):
        return "BASELINE_FAILED"
    if any(message in log for message in INCOMPLETE_MESSAGES):
        return "INCOMPLETE"
    return "RUNNER_FAILED"


def complete_verdicts(matched: dict[str, str], generated: dict[str, int | None]) -> bool:
    return matched.keys() == generated.keys() and all(
        code is not None and matched[key] == TERMINAL_STOCK_VERDICTS.get(code)
        for key, code in generated.items()
    )


def zero_key_patterns(patterns: list[str], generated: dict[str, int | None]) -> list[str]:
    return [
        pattern for pattern in patterns if not any(fnmatchcase(key, pattern) for key in generated)
    ]


@dataclass(frozen=True, slots=True)
class Workspace:
    project: Path
    mirror: Path
    env: dict[str, str]


def pytest_collection_modifyitems(session: pytest.Session, items: list[pytest.Item]) -> None:
    """Filter by equality: pytest's built-in --deselect matches node prefixes."""
    domain = os.environ["MUTATION_ADVISORY_DOMAIN"]
    reasons = DESELECTION_REASONS[domain]
    remaining, deselected = [], []
    for item in items:
        (deselected if item.nodeid in reasons else remaining).append(item)
    if deselected:
        session.config.hook.pytest_deselected(items=deselected)
        items[:] = remaining
    # The clean and mutant phases can collect an explicit subset. Only a complete
    # full-suite collection can tell us that a configured ID no longer exists.
    if session.config.args == [SUITES[domain]] and not session.testsfailed:
        missing = reasons.keys() - {item.nodeid for item in deselected}
        write_json(session.config.rootpath / DESELECTION_COLLECTION, sorted(missing))


def prepare(
    root: Path, head: str, domain: str, scratch: Path, targets: dict[str, list[str]]
) -> Workspace:
    package = PACKAGES[domain]
    clone, mirror = scratch / "clean", scratch / "snapshot" / "mutants"
    git(root, "clone", "--quiet", "--shared", "--no-checkout", str(root), str(clone))
    git(clone, "checkout", "--quiet", "--detach", head)
    project = clone / package
    # Copy src before Python starts: it caches misses for PYTHONPATH directories
    # that do not yet exist. Mutmut rewrites the selected files in this mirror.
    shutil.copytree(clone, mirror, symlinks=True)
    mutants = mirror / package
    pytest_args = ["-n", "0", "--no-cov", "-p", "no:rerunfailures"]
    paths = dict.fromkeys((mutants / "src", mirror / "src", mirror / "acceptance/src", mirror))
    # Pytest prepends configured pythonpath entries. Use a separate import name
    # so the snapshot's older mutation_advisory module cannot shadow this plugin.
    tool = Path(__file__).resolve()
    plugin = scratch / "plugin" / "_nci_sip_advisory_plugin.py"
    plugin.parent.mkdir()
    shutil.copyfile(tool, plugin)
    paths.update(dict.fromkeys((plugin.parent, tool.parents[2])))
    pytest_args.extend(("-p", plugin.stem))
    configuration = tomli_w.dumps(
        {
            "tool": {
                "mutmut": {
                    "source_paths": ["src"],
                    # Stock copies this config; the fresh stats child must not
                    # resolve mutants_dir to its own cwd when it reads the copy.
                    "mutants_dir": os.path.relpath(mutants, project),
                    "also_copy": [],
                    "only_mutate": [escape(file) for file in targets],
                    "use_git_change_detection": False,
                    "process_isolation": "forkserver",
                    "forkserver_warmup": "none",
                    "pytest_add_cli_args_test_selection": [SUITES[domain]],
                    "pytest_add_cli_args": pytest_args,
                }
            }
        }
    )
    with (project / "pyproject.toml").open("a") as stream:
        stream.write("\n" + configuration)
    env = dict(os.environ) | {
        "PYTHONPATH": os.pathsep.join(map(str, paths)),
        "PYTEST_ADDOPTS": "",
        "MUTATION_ADVISORY_DOMAIN": domain,
    }
    env.pop("SELFTEST_SHARD", None)
    return Workspace(project, mutants, env)


def stock_phase(work: Workspace, log: Path, timeout: int, *args: str) -> tuple[int, float | None]:
    mutmut = Path(sys.executable).with_name("mutmut")
    try:
        return run_stock(mutmut, work.project, work.env, log, *args, timeout=timeout), None
    except subprocess.TimeoutExpired as error:
        return 1, error.timeout


def collect(
    work: Workspace,
    evidence: Path,
    patterns: list[str],
    *,
    sources: Iterable[str],
    run_seconds: int = RUN_SECONDS,
) -> Collection:
    log, results = evidence / "run.log", evidence / "results.txt"
    try:
        run_exit, run_timeout = stock_phase(
            work, log, run_seconds, "run", "--max-children", "2", *patterns
        )
        results_exit, results_timeout = stock_phase(
            work, results, RESULTS_SECONDS, "results", "--all", "true"
        )
    finally:
        raw_files = retain_raw(work.mirror, evidence)
    timeouts = {
        phase: seconds
        for phase, seconds in (("run", run_timeout), ("results", results_timeout))
        if seconds is not None
    }
    # Stock prints one newline-terminated row per observation. Retain the file as-is,
    # but never count a row whose write was interrupted.
    stock, _, tail = results.read_text(errors="replace").rpartition("\n")
    matched = read_stock_results(stock, patterns)
    generated, raw_incomplete = raw_inventory(raw_files, evidence / "raw", sources, patterns)
    incomplete = any((raw_incomplete, tail, not complete_verdicts(matched, generated)))
    status = observation(
        run_exit,
        results_exit,
        log,
        incomplete=incomplete,
        timed_out=bool(timeouts),
    )
    # Stock labels pytest's internal error (exit 3) as killed. Keep the stock
    # verdict count while reporting the runner fault independently.
    errors = sorted(key for key, raw in generated.items() if raw == PYTEST_INTERNAL_ERROR)
    stock_counts = dict(Counter(matched.values()))
    report = Collection(
        status="RUNNER_FAILED" if errors else status,
        incomplete=any((incomplete, status == "INCOMPLETE")),
        pytest_internal_errors=errors,
        timeouts=timeouts,
        stock_counts=stock_counts,
    )
    if not any(
        (run_exit, results_exit, timeouts, tail, raw_incomplete, matched.keys() - generated.keys())
    ):
        report["zero_key_patterns"] = zero_key_patterns(patterns, generated)
    return report


def retain_raw(mirror: Path, evidence: Path) -> list[Path]:
    files = []
    for path in (mirror / "src").rglob("*.py.meta"):
        relative = path.relative_to(mirror)
        destination = evidence / "raw" / relative
        destination.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path, destination)
        files.append(destination)
    return files


def stock_inventory(path: Path) -> tuple[dict[str, int | None], bool]:
    metadata: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise ValueError(f"Invalid stock metadata: {path}")
    exits: object = metadata.get("exit_code_by_key")
    if not isinstance(exits, dict):
        raise ValueError(f"Invalid stock exit inventory: {path}")
    valid = {key: code for key, code in exits.items() if code is None or type(code) is int}
    # Mutmut 3.10 writes every generated key to the exit map, including null
    # exits before testing. Some generated keys have no source span, not vice versa.
    spans: object = metadata.get("source_span_by_key")
    trusted = all(
        (len(valid) == len(exits), isinstance(spans, dict) and spans.keys() <= exits.keys())
    )
    return valid, trusted


def raw_inventory(
    files: list[Path], raw_root: Path, sources: Iterable[str], patterns: list[str]
) -> tuple[dict[str, int | None], bool]:
    expected_files = {raw_root / f"{source}.meta" for source in sources}
    incomplete = not expected_files.issubset(files)
    generated = {}
    for path in files:
        try:
            exits, trusted = stock_inventory(path)
        except ValueError:
            incomplete = True
            continue
        if not trusted:
            incomplete = True
        generated.update(exits)
    return {key: code for key, code in generated.items() if in_scope(key, patterns)}, incomplete


def uncollected_deselections(mirror: Path) -> object:
    try:
        return json.loads((mirror / DESELECTION_COLLECTION).read_text())
    except FileNotFoundError:
        return None  # No complete collection, not an empty list of missing IDs.


def deselection_details(domain: str, report: dict[str, object]) -> str:
    reasons = report.get(f"{domain}_deselection_reasons")
    if not isinstance(reasons, dict):
        return ""
    label = "self-test" if domain == "selftest" else "unit"
    lines = [f"Configured {label} deselections:", ""]
    lines.extend(f"- `{node}`: {reason}" for node, reason in reasons.items())
    lines.extend(("", f"Uncollected {label} deselection IDs:", ""))
    missing = report.get(f"uncollected_{domain}_deselections")
    if not isinstance(missing, list):
        lines.append(f"Unavailable: full {label} collection did not complete.")
    elif not missing:
        lines.append("None.")
    else:
        lines.extend(f"- `{node}`" for node in missing)
    return "\n\n" + "\n".join(lines)


def show_report(domain: str, report: dict[str, object]) -> None:
    summary = f"Mutation advisory ({domain}): {report['status']}"
    fields = (
        ("reason", "Reason"),
        ("incomplete", "Incomplete evidence"),
        ("timeouts", "Command timeouts (seconds)"),
        ("pytest_internal_errors", "Pytest internal error keys"),
        ("stock_counts", "Stock outcome counts"),
        ("zero_key_patterns", "Patterns with zero generated keys"),
    )
    details = "\n\n".join(f"{label}: {report[key]}" for key, label in fields if key in report)
    if details:
        summary += f"\n\n{details}"
    summary += deselection_details(domain, report)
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
            run_seconds = (
                MANUAL_SELFTEST_RUN_SECONDS
                if (os.environ.get("GITHUB_EVENT_NAME"), args.domain)
                == ("workflow_dispatch", "selftest")
                else RUN_SECONDS
            )
            report["stock_run_limit_seconds"] = run_seconds
            with TemporaryDirectory(prefix="mutation-advisory-") as temporary:
                workspace = prepare(root, head, args.domain, Path(temporary), targets)
                try:
                    report.update(
                        collect(
                            workspace, evidence, patterns, sources=targets, run_seconds=run_seconds
                        )
                    )
                finally:
                    report[f"{args.domain}_deselection_reasons"] = DESELECTION_REASONS[args.domain]
                    report[f"uncollected_{args.domain}_deselections"] = uncollected_deselections(
                        workspace.mirror
                    )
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
