"""Fixed job dispatch over a committed source snapshot, with independently retained evidence."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from scripts.operator_evidence import bind_original, finish_evidence
from scripts.operator_files import SCRATCH_HOLD
from scripts.operator_process import run_owned, watch_parent
from scripts.operator_source import archive_source
from scripts.operator_worker import clean_environment
from scripts.portal_jobs import RUNNABLE_PROFILES, RunnableProfile, is_runnable_profile
from scripts.portal_store import EvidenceStore
from scripts.processes import StopConfirmation, StopObservation, exit_on_sigterm
from scripts.vocabulary import JobOutcome

ROOT = Path(__file__).resolve().parents[1]


def execute_job(
    job: dict[str, Any],
    directory: Path,
    cancelled: threading.Event,
    *,
    store: EvidenceStore,
) -> JobOutcome:
    profile = job["profile"]
    if not is_runnable_profile(profile):
        raise ValueError("Choose an enabled reviewed profile")
    directory = directory.resolve()
    directory.mkdir(mode=0o700)
    command = [
        sys.executable,
        "-m",
        "scripts.operator_execution",
        "--directory",
        str(directory),
        "--commit",
        job["commit"],
        "--profile",
        profile,
    ]
    seconds = 900 if profile == "acceptance-http-fixture" else 240
    hold = directory / SCRATCH_HOLD
    # Publish the hold before launching: a restarted controller must not prune this directory.
    hold.touch(mode=0o600, exist_ok=False)
    stop = StopObservation()
    try:
        result = run_owned(
            command,
            directory=directory,
            environment=clean_environment(directory),
            seconds=seconds,
            cancelled=cancelled,
            stop_observation=stop,
        )
        return finish_evidence(job, directory, result, store)
    finally:
        if stop.confirmation is StopConfirmation.NO_DENIAL:
            hold.unlink()
            _clean_scratch(directory)


def _clean_scratch(directory: Path) -> None:
    # A killed worker cannot run TemporaryDirectory cleanup; the parent owns these paths.
    paths = [directory / "source", *(directory / "bundle").glob("worker-*")]
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)


def _run(command: list[str], source: Path, environment: dict[str, str]) -> int:
    return subprocess.run(  # noqa: S603 - fixed inventory or reviewed worker command, no shell
        command,
        cwd=source,
        env=environment,
        check=False,
        stdin=subprocess.DEVNULL,  # output is inherited: the controller keeps it in worker.log
    ).returncode


def _perform(directory: Path, commit: str, profile: RunnableProfile) -> int:
    source = directory / "source"
    archive_source(ROOT, commit, source)
    environment = clean_environment(directory, source=source)
    kind = "acceptance" if profile == "acceptance-http-fixture" else "benchmark"
    bundle = directory / "bundle"
    status = _run(
        [
            sys.executable,
            "-m",
            "scripts.operator_inventory",
            "--output",
            str(bundle),
            "--kind",
            kind,
        ],
        source,
        environment,
    )
    if status:
        return status
    bind_original(directory, commit)
    return _run(
        [
            sys.executable,
            "-m",
            "scripts.operator_worker",
            profile,
            "--output",
            str(bundle / "report.json"),
        ],
        source,
        environment,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--profile", choices=RUNNABLE_PROFILES, required=True)
    args = parser.parse_args()
    return _perform(args.directory, args.commit, args.profile)


if __name__ == "__main__":
    exit_on_sigterm()
    watch_parent()
    raise SystemExit(main())
