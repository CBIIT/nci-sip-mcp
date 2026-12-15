"""Check exact-main CI and clean server image and Python audit evidence for Release."""

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass

AUDIT_JOB_NAME = "pip-audit"
AUDIT_CLEAN_STEP = "Record clean Python audit for Release"
IMAGE_JOB_NAME = "container (amd64)"
IMAGE_CLEAN_STEP = "Record clean server image scan for Release"


@dataclass(frozen=True, slots=True)
class AuditRun:
    identifier: int
    attempt: int


def _positive_integer(value: object, label: str = "Audit run") -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{label} has an invalid identity")
    return value


def _audit_run(value: object, sha: str) -> AuditRun:
    if not isinstance(value, dict):
        raise ValueError("Audit run must be an object")
    expected = {"head_sha": sha, "head_branch": "main", "path": ".github/workflows/audit.yml"}
    if any(value.get(key) != item for key, item in expected.items()):
        raise ValueError("Audit run identity does not match the main commit")
    if value.get("event") not in ("push", "schedule", "workflow_dispatch"):
        raise ValueError("Audit run was not a main audit")
    return AuditRun(_positive_integer(value.get("id")), _positive_integer(value.get("run_attempt")))


def _page(value: object, key: str) -> tuple[int, list[object]]:
    if not isinstance(value, dict):
        raise ValueError("Audit page must be an object")
    count, rows = value.get("total_count"), value.get(key)
    if type(count) is not int or not isinstance(rows, list):
        raise ValueError("Audit page has no complete inventory")
    return count, rows


def _records(value: object, key: str) -> list[object]:
    if not isinstance(value, list) or not value:
        raise ValueError("Audit response must contain its pages")
    pages = [_page(item, key) for item in value]
    rows: list[object] = []
    for _, page in pages:
        rows.extend(page)
    if any(count != len(rows) for count, _ in pages):
        raise ValueError("Audit inventory is incomplete")
    return rows


def _newest_audit(rows: list[object], sha: str) -> AuditRun:
    if not rows:
        raise ValueError("No Audit run for the main commit")
    runs = [_audit_run(row, sha) for row in rows]
    if len({run.identifier for run in runs}) != len(runs):
        raise ValueError("Audit run inventory repeats identities")
    return max(runs, key=lambda run: run.identifier)


def _job(value: object, identifier: int) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Audit job must be an object")
    _positive_integer(value.get("id"), "Audit job")
    if _positive_integer(value.get("run_id")) != identifier:
        raise ValueError("Audit job belongs to a different run")
    if not isinstance(value.get("name"), str) or not value["name"]:
        raise ValueError("Audit job has no name")
    return value


def _audit_jobs(rows: list[object], identifier: int) -> list[dict]:
    jobs = [_job(row, identifier) for row in rows]
    if len({job["id"] for job in jobs}) != len(jobs):
        raise ValueError("Audit job inventory repeats identities")
    return jobs


def _clean_step(steps: object, name: str) -> bool:
    if not isinstance(steps, list):
        return False
    verdicts = [
        (step.get("status"), step.get("conclusion"))
        for step in steps
        if isinstance(step, dict) and step.get("name") == name
    ]
    return verdicts == [("completed", "success")]


def _require_python_job(jobs: list[dict]) -> None:
    matching = [job for job in jobs if job.get("name") == AUDIT_JOB_NAME]
    if len(matching) != 1:
        raise ValueError("Audit has no unique Python audit job")
    if matching[0].get("status") != "completed" or matching[0].get("conclusion") != "success":
        raise ValueError("Python audit has not completed successfully")
    if not _clean_step(matching[0].get("steps"), AUDIT_CLEAN_STEP):
        raise ValueError("Python audit has no successful clean verdict")


def _actions_api(route: str, label: str = "Audit") -> object:
    try:
        output = subprocess.check_output(  # noqa: S603 - fixed gh API command, no shell
            ["gh", "api", "--paginate", "--slurp", route],  # noqa: S607 - runner tool
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"{label} API request failed") from error
    return json.loads(output)


def verify_audit(repository: str, sha: str) -> None:
    route = (
        f"repos/{repository}/actions/workflows/audit.yml/runs"
        f"?head_sha={sha}&branch=main&per_page=100"
    )
    run = _newest_audit(_records(_actions_api(route), "workflow_runs"), sha)
    _require_python_job(_attempt_jobs(repository, run.identifier, run.attempt))


def _attempt_jobs(
    repository: str, identifier: int, attempt: int, label: str = "Audit"
) -> list[dict]:
    route = f"repos/{repository}/actions/runs/{identifier}/attempts/{attempt}/jobs?per_page=100"
    return _audit_jobs(_records(_actions_api(route, label), "jobs"), identifier)


@dataclass(frozen=True, slots=True)
class CIRun:
    identifier: int
    successful: bool
    attempt: int | None


def matching_run(value: object, sha: str) -> CIRun:
    if not isinstance(value, dict):
        raise ValueError("CI run must be an object")
    expected = {
        "head_sha": sha,
        "head_branch": "main",
        "event": "push",
        "path": ".github/workflows/ci.yml",
    }
    if any(value.get(key) != expected_value for key, expected_value in expected.items()):
        raise ValueError("CI run identity does not match the main commit")
    identifier = _positive_integer(value.get("id"), "CI run")
    attempt = value.get("run_attempt")
    return CIRun(
        identifier,
        value.get("conclusion") == "success",
        attempt if type(attempt) is int and attempt > 0 else None,
    )


def require_success(response: object, sha: str) -> CIRun:
    if not isinstance(response, dict):
        raise ValueError("CI response must be an object")
    rows = response.get("workflow_runs")
    if not isinstance(rows, list) or not rows:
        raise ValueError("No CI run for the main commit")
    runs = [matching_run(row, sha) for row in rows]
    # GitHub run IDs increase across runs; an API-order change must not pick an older success.
    latest = max(runs, key=lambda row: row.identifier)
    if not latest.successful:
        raise ValueError("Newest CI run has not completed successfully")
    return latest


def _require_clean_image(repository: str, run: CIRun) -> None:
    if run.attempt is None:
        raise ValueError("CI has no valid run attempt for the server image scan")
    jobs = _attempt_jobs(repository, run.identifier, run.attempt, "CI")
    verdicts = [
        (job.get("status"), job.get("conclusion"), _clean_step(job.get("steps"), IMAGE_CLEAN_STEP))
        for job in jobs
        if job.get("name") == IMAGE_JOB_NAME
    ]
    if verdicts != [("completed", "success", True)]:
        raise ValueError("CI has no successful clean server image verdict")


def verify_ci(repository: str, sha: str, *, clean_image: bool = False) -> None:
    """Require successful exact-main CI, and before tagging also require a clean image."""
    route = (
        f"repos/{repository}/actions/workflows/ci.yml/runs"
        f"?head_sha={sha}&branch=main&event=push&per_page=100"
    )
    try:
        output = subprocess.check_output(  # noqa: S603 - fixed gh command, no shell
            ["gh", "api", route],  # noqa: S607 - required runner tool
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as error:
        # Never print an upstream body, command output or credential.
        raise ValueError("CI API request failed") from error
    latest = require_success(json.loads(output), sha)
    if clean_image:
        _require_clean_image(repository, latest)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sha")
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    try:
        repository = os.environ["GITHUB_REPOSITORY"]
        if args.audit:
            verify_audit(repository, args.sha)
        else:
            verify_ci(repository, args.sha, clean_image=True)
    except ValueError as error:
        next_step = (
            "Wait for a clean Python verdict in Audit, then run gh workflow run release.yml."
            if args.audit
            else "Require successful CI and a clean server image scan for this main SHA."
        )
        print(f"Release refused: {error}. {next_step}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
