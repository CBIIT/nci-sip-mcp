"""Owned scratch snapshots and deterministic child-pytest evidence classification."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import current_thread, main_thread
from time import monotonic, sleep
from types import FrameType

from coverage import CoverageData
from pytest import ExitCode
from scripts.processes import OBSERVE_INTERVAL, STOP_SECONDS, reap_owned, stop
from scripts.processes import OwnedGroup as _Owner
from scripts.processes import observe_exit as _observe
from scripts.processes import signal_owned as _signal_owned
from scripts.processes import terminal_group as _terminal_group

# An ordinary runner has STOP_SECONDS of grace plus STOP_SECONDS for final KILL/reap.
# A scheduler must let that entire nested cleanup finish before its own final KILL.
# Leave one second for unwinding after those waits; remeasure if nested cleanup changes.
WORKER_CLEANUP_SECONDS = 2 * STOP_SECONDS + 1
# Reserve a final bounded KILL/reap interval after nested workers' cleanup grace.
OWNED_CLEANUP_SECONDS = WORKER_CLEANUP_SECONDS + STOP_SECONDS


@dataclass(slots=True)
class _Cancellation:
    requested: KeyboardInterrupt | None = None


def _wait_exit(
    pid: int, deadline: float, cancel: Callable[[], KeyboardInterrupt | None] | None = None
) -> int | None:
    while True:
        if cancel is not None and (interruption := cancel()) is not None:
            raise interruption
        status = _observe(pid)
        if status is not None or monotonic() >= deadline:
            return status
        sleep(min(OBSERVE_INTERVAL, max(0, deadline - monotonic())))


def _grace_complete(owner: _Owner, deadline: float, grace: float) -> bool:
    while monotonic() < grace:
        if _terminal_group(owner, deadline):
            return True
        sleep(min(OBSERVE_INTERVAL, max(0, grace - monotonic())))
    return False


def _kill_owned(owner: _Owner, deadline: float) -> None:
    if _signal_owned(owner, signal.SIGKILL, deadline) and _wait_exit(owner.pid, deadline) is None:
        raise TimeoutError("Owned child survived final SIGKILL")


def _cleanup_group(owner: _Owner, deadline: float, grace_seconds: float) -> None:
    # Denied TERM is not permission to escalate; only successful TERM opens grace.
    if not _signal_owned(owner, signal.SIGTERM, deadline):
        return
    grace = min(deadline, monotonic() + grace_seconds)
    try:
        terminal = _grace_complete(owner, deadline, grace)
    except (OSError, ValueError, subprocess.SubprocessError) as inspection:
        # Inspection cannot forfeit final cleanup of the original anchored group.
        # _signal_owned rechecks the unreaped anchor; no discovered PID is signalled.
        try:
            # A worker may still be reaping its separate-session runner. Failed
            # inspection cannot shorten its original cooperative grace deadline.
            while monotonic() < grace:
                sleep(min(OBSERVE_INTERVAL, max(0, grace - monotonic())))
            _kill_owned(owner, deadline)
        except BaseException as final:  # noqa: BLE001 - retain both original cleanup failures
            raise BaseExceptionGroup(
                "Owned inspection and final cleanup failed", [inspection, final]
            ) from None
        raise
    if not terminal:
        _kill_owned(owner, deadline)


def _finish_owned(
    process: subprocess.Popen[bytes], owner: _Owner, *, worker_cleanup: bool = False
) -> None:
    grace = WORKER_CLEANUP_SECONDS if worker_cleanup else STOP_SECONDS
    budget = OWNED_CLEANUP_SECONDS if worker_cleanup else 2 * STOP_SECONDS
    deadline = monotonic() + budget
    failure = None
    try:
        _cleanup_group(owner, deadline, grace)
    except BaseException as error:  # noqa: BLE001 - retain cleanup failure through actual-parent reap
        failure = error
    reap_owned(process, deadline, failure)


DOMAINS = {
    "unit": (".", "tests"),
    "selftest": ("acceptance", "selftests"),
    "fixture": ("acceptance", "tests"),
}
FIXTURE = {
    "NCI_SIP_ACCEPTANCE_MODE": "fixture",
    "NCI_SIP_ACCEPTANCE_SECURITY_SERVER": "python ../scripts/permissions_fixture.py",
    "NCI_SIP_ACCEPTANCE_PREPARE": (
        'nci-sip-mcp index-sample $(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")'
    ),
}


@contextmanager
def snapshot(root: Path):
    with tempfile.TemporaryDirectory(prefix="mutation-") as temporary:
        scratch = Path(temporary).resolve() / "source"
        if (root / ".git").exists():
            subprocess.run(  # noqa: S603 - fixed git command, owned paths
                ["git", "clone", "--quiet", "--no-hardlinks", str(root), str(scratch)],  # noqa: S607
                check=True,
                capture_output=True,
            )
        shutil.copytree(
            root,
            scratch,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                ".git",
                ".venv",
                ".pdm-build",
                ".hypothesis",
                "__pycache__",
                ".coverage*",
                ".pytest_cache",
                # Pytest renames or removes this sibling while publishing .pytest_cache.
                "pytest-cache-files-*",
                ".nci-si-mcp",
                "tmp",
                "node_modules",
                ".ruff_cache",
            ),
        )
        # A separate object database/index prevents child git operations reaching the caller.
        subprocess.run(["git", "init", "-q", str(scratch)], check=True, capture_output=True)  # noqa: S603,S607
        yield scratch


def environment(scratch: Path, work: Path) -> dict[str, str]:
    prefixes = (
        "COVERAGE",
        "PYTEST",
        "GIT_",
        "NCI_SI_",
        "NCI_SIP_",
        "PDM_",
        "MUTATION_",
        "SELFTEST_",
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith(prefixes)}
    env.update(
        {
            "PYTHONDONTWRITEBYTECODE": "1",
            "NCI_SIP_DATA_DIR": str(work / "data"),
            # tempfile owns unique child directories; nesting its root under evidence breaks
            # macOS AF_UNIX's 104-byte socket path limit in HTTP integration tests.
            "TMPDIR": tempfile.gettempdir(),
            "TMP": tempfile.gettempdir(),
            "TEMP": tempfile.gettempdir(),
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), env.get("PATH", ""))),
        }
    )
    # PYTHONPATH reaches both imports in the pytest interpreter and installed console children.
    paths = [scratch / "src", scratch / "acceptance/src", scratch, Path(__file__).parents[2]]
    env["PYTHONPATH"] = os.pathsep.join(map(str, paths))
    return env


@contextmanager
def runner_termination():
    # Nested pytest workers normally die on SIGTERM without unwinding. Their child
    # sessions escape the scheduler's group, so the waiting owner must clean them.
    cancellation = _Cancellation()
    if current_thread() is not main_thread():
        yield cancellation
        return
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def defer(_signum: int, _frame: FrameType | None) -> None:
        # Record once; launch, resource closure and bounded cleanup never unwind
        # asynchronously. Execution observes this same exception at a checkpoint.
        if cancellation.requested is None:
            cancellation.requested = KeyboardInterrupt()

    failures: list[BaseException] = []
    try:
        for sig in previous:
            signal.signal(sig, defer)
        yield cancellation
    except BaseException as error:  # noqa: BLE001 - retain original failure through handler restoration
        failures.append(error)
    finally:
        for sig, disposition in previous.items():
            try:
                signal.signal(sig, disposition)
            except BaseException as error:  # noqa: BLE001 - attempt both restores and retain each failure
                failures.append(error)
    # Restoration still belongs to this scope: reconcile only after its latch
    # handlers have handed control back to the caller's signal dispositions.
    _raise_cancelled_failure(failures, cancellation.requested)


def _raise_cancelled_failure(
    failures: list[BaseException], interruption: KeyboardInterrupt | None
) -> None:
    if interruption is not None and not any(
        _contains_exception(error, interruption) for error in failures
    ):
        failures.append(interruption)
    if len(failures) == 1:
        raise failures[0]
    if failures:
        raise BaseExceptionGroup("Runner scope failed", failures) from None


def _contains_exception(error: BaseException, target: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return any(_contains_exception(nested, target) for nested in error.exceptions)
    return error is target


def _finish_process(
    process: subprocess.Popen[bytes] | None, owner: _Owner | None, worker_cleanup: bool
) -> None:
    if process is None:
        return
    if owner is None:
        stop(process)  # Broken launch: only the direct child belongs to us.
    elif worker_cleanup:
        _finish_owned(process, owner, worker_cleanup=True)
    else:
        _finish_owned(process, owner)


def _cleanup_process(
    process: subprocess.Popen[bytes] | None,
    owner: _Owner | None,
    worker_cleanup: bool,
    failure: BaseException | None,
) -> None:
    try:
        _finish_process(process, owner, worker_cleanup)
    except BaseException as cleanup:
        if failure is not None:
            raise BaseExceptionGroup(
                "Runner and owned cleanup failed", [failure, cleanup]
            ) from None
        raise
    if failure is not None:
        raise failure


def program(
    command: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    log: Path,
    *,
    worker_cleanup: bool = False,
):
    """Run an owned session; scheduler callers allow nested workers' full cleanup budget."""
    with runner_termination() as cancellation, log.open("wb") as stream:
        process = None
        owner = None
        failure = None
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed Python executable and argument arrays
                command,
                cwd=cwd,
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            if (os.getpgid(process.pid), os.getsid(process.pid)) != (process.pid, process.pid):
                raise ValueError(f"Child {process.pid} does not own its process group/session")
            owner = _Owner(process.pid, os.geteuid(), os.getuid())
            # Only execution checks the latch; final KILL waits never cancel.
            status = _wait_exit(process.pid, monotonic() + timeout, lambda: cancellation.requested)
        except BaseException as error:  # noqa: BLE001 - preserve cancellation while cleanup runs
            failure = error
            status = None
        _cleanup_process(process, owner, worker_cleanup, failure)
        return status


def classify(
    status: int | None,
    evidence: Path,
    mutated_file: Path | None = None,
    *,
    exhaustive: bool = False,
) -> dict:
    if status is None:
        return {"outcome": "TIMEOUT"}
    rows = (
        [json.loads(line) for line in evidence.read_text().splitlines()]
        if evidence.exists()
        else []
    )
    if exhaustive:
        return exhaustive_outcome(status, rows, mutated_file)
    return evidence_outcome(status, rows, mutated_file)


def failed_rows(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["outcome"] == "failed"]


def exhaustive_outcome(status: int, rows: list[dict], mutated_file: Path | None) -> dict:
    failed = failed_rows(rows)
    if (status, {row["phase"] for row in failed}) == (1, {"call"}):
        return {
            **call_kill(status, failed[:1]),
            "kill_nodes": sorted({row["node"] for row in failed}),
        }
    kill = import_kill(status, failed[:1], mutated_file)
    if kill and all(import_failure(row, mutated_file) for row in failed[1:]):
        # Exhaustive execution overrides project maxfail, so it has no stop notices.
        # Preserve its qualifying primary failures; none is a failing test call.
        return {**kill, "failures": failed}
    return evidence_outcome(status, rows, mutated_file)


def evidence_outcome(status: int, rows: list[dict], mutated_file: Path | None = None) -> dict:
    failed = failed_rows(rows)
    kill = call_kill(status, failed) or import_kill(status, failed, mutated_file)
    if kill:
        return kill
    if status not in (0, 5) or failed:
        return {"outcome": "INFRA", "status": status, "failures": failed}
    return successful_calls(rows)


def successful_calls(rows: list[dict]) -> dict:
    calls = [row for row in rows if (row["phase"], row["outcome"]) == ("call", "passed")]
    return {"outcome": "SURVIVED" if calls else "NO_TESTS"}


def call_kill(status: int, failed: list[dict]) -> dict:
    if status == 1 and len(failed) == 1 and failed[0]["phase"] == "call":
        return {
            "outcome": "KILLED",
            "node": failed[0]["node"],
            "phase": "call",
            "kind": "assertion" if failed[0]["assertion"] else "error",
        }
    return {}


def import_kill(status: int, failed: list[dict], mutated_file: Path | None) -> dict:
    # Whole-module selection reports TESTS_FAILED; precise nodes can report USAGE_ERROR.
    # pytest -x reports its own stop after the import failure as a further collection failure
    # of the session; the probe marks it, and only notices after the failure are set aside.
    # import_failure also refuses a marked first row, so a run led by a notice is never a kill.
    notices = [row for row in failed[1:] if stop_notice(row)]
    if (
        status not in (ExitCode.TESTS_FAILED, ExitCode.INTERRUPTED, ExitCode.USAGE_ERROR)
        or len(failed) != 1 + len(notices)
        or not import_failure(failed[0], mutated_file)
    ):
        return {}
    kill = {"outcome": "KILLED", "kind": "import", "phase": "collection", "node": failed[0]["node"]}
    return kill | ({"stop_notices": notices} if notices else {})


def import_failure(row: dict, mutated_file: Path | None) -> bool:
    # A primary failure carries no stop marker of any value: a notice never stands in for it.
    return (
        mutated_file is not None
        and "stop_notice" not in row
        and row["phase"] == "collection"
        and not row.get("exception", "").startswith("SystemExit")
        and str(mutated_file.resolve()) in row.get("traceback_paths", [])
    )


def stop_notice(row: dict) -> bool:
    return row["phase"] == "collection" and row.get("stop_notice") is True


def run_domain(
    scratch: Path,
    domain: str,
    selected: list[str],
    timeout: float,
    *,
    baseline: bool = False,
    mutated_file: Path | None = None,
    exhaustive: bool = False,
) -> tuple[dict, Path]:
    directory, default = DOMAINS[domain]
    work = Path(tempfile.mkdtemp(prefix=f"evidence-{domain}-", dir=scratch.parent))
    # Keep instrumentation independent of the subject, including probe self-mutations.
    shutil.copyfile(Path(__file__).with_name("mutation_probe.py"), work / "_mutation_evidence.py")
    env = environment(scratch, work)
    evidence = work / "events.jsonl"
    env["MUTATION_EVIDENCE"] = str(evidence)
    env["COVERAGE_FILE"] = str(work / ".coverage")
    args = [
        sys.executable,
        "-c",
        (
            f"import sys; sys.path.insert(0, {str(work)!r}); "
            "import pytest; raise SystemExit(pytest.main(sys.argv[1:]))"
        ),
        "-p",
        "_mutation_evidence",
        "-n",
        "4" if baseline else "0",
        *(["--maxfail=0"] if exhaustive else ["-x"]),
        "--rootdir",
        str(scratch / directory),
        # Concurrent children must not clean one shared pytest-current temporary tree.
        "--basetemp",
        str(work / "pytest-tmp"),
        *(selected or [default]),
    ]
    args += coverage_args(scratch, work, baseline, env)
    if domain == "fixture":
        env.update(FIXTURE)
        args += ["--report=fixture.json"]
    log = work / "pytest.log"
    started = monotonic()
    status = program(args, scratch / directory, env, timeout, log)
    elapsed = monotonic() - started
    result = classify(status, evidence, mutated_file, exhaustive=exhaustive)
    if baseline and result["outcome"] == "KILLED":
        result["outcome"] = "INFRA"
    result.update(domain=domain, log=log.read_text(errors="replace"), elapsed_seconds=elapsed)
    return result, work / ".coverage"


def coverage_args(
    scratch: Path,
    work: Path,
    baseline: bool,
    env: dict[str, str],
    *,
    data_file: Path | None = None,
) -> list[str]:
    if not baseline:
        return ["--no-cov"]
    config = work / ".coveragerc"
    env["COVERAGE_PROCESS_START"] = str(config)
    sources = [str(scratch / name) for name in ("src", "scripts", "acceptance/src")]
    # Children reread this file and resolve a relative data file against their own working
    # directory; an absolute one keeps the data of children started elsewhere.
    destination = f"data_file = {data_file}\n" if data_file else ""
    config.write_text(
        "[run]\nbranch = True\ncore = ctrace\npatch = subprocess\n"
        "context = ${MUTATION_COVERAGE_CONTEXT-}\n"
        + "source =\n    "
        + "\n    ".join(sources)
        + "\n"
        + destination
    )
    return [
        f"--cov-config={config}",
        *(f"--cov={source}" for source in sources),
        "--cov-context=test",
        "--cov-fail-under=0",
        "--cov-report=",
    ]


def coverage_map(data_file: Path, scratch: Path) -> dict[str, dict[int, list[str]]]:
    if not data_file.exists():
        raise ValueError(f"Missing baseline coverage: {data_file}")
    data = CoverageData(basename=str(data_file))
    data.read()
    result = {}
    for name in data.measured_files():
        path = Path(name).resolve()
        if path.is_relative_to(scratch):
            result[path.relative_to(scratch).as_posix()] = data.contexts_by_lineno(name)
    return result


def baseline(root: Path, timeout: float, *, timings: list[dict] | None = None) -> dict:
    result = {}
    with snapshot(root) as scratch:
        for domain in ("unit", "selftest", "fixture"):
            outcome, data = run_domain(scratch, domain, [], timeout, baseline=True)
            if timings is not None:
                timings.append(
                    {key: outcome[key] for key in ("domain", "outcome", "elapsed_seconds")}
                )
            if outcome["outcome"] != "SURVIVED":
                raise ValueError(f"Baseline {domain} failed: {outcome}")
            result[domain] = coverage_map(data, scratch)
    return result


def selection(
    mapping: dict,
    file: str,
    line: int,
    end_line: int,
    *,
    fallback: tuple[int, int] | None = None,
) -> dict[str, list[str]]:
    result = {}
    for domain, files in mapping.items():
        lines = files.get(file, {})
        contexts = line_contexts(lines, line, end_line, fallback)
        if not contexts:
            continue
        if "" in contexts:
            # Collection imports cannot identify every consumer of constants or decorators.
            contexts = {context for values in lines.values() for context in values}
        result[domain] = context_tests(contexts)
    return result


def context_tests(contexts: set[str]) -> list[str]:
    tests = set()
    for context in contexts:
        if not context:
            continue
        node, _, phase = context.rpartition("|")
        if "::" not in node or phase not in {"run", "setup", "teardown"}:
            raise ValueError(f"Unrecognized coverage context: {context!r}")
        if phase == "run":
            tests.add(node)
    # Import/setup/teardown alone have no call owner and retain the whole-domain fallback.
    return sorted(tests)


def line_contexts(
    lines: dict, start: int, end: int, fallback: tuple[int, int] | None = None
) -> set[str]:
    contexts = {
        context
        for number, values in lines.items()
        if start <= int(number) <= end
        for context in values
    }
    # Default expressions can have no traceable line despite calls covering the body.
    if not contexts and fallback is not None:
        return line_contexts(lines, *fallback)
    return contexts
