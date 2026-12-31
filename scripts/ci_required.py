"""Require success from every CI job except the explicitly conditional jobs."""

import json
import os
import sys

ALLOWED_SKIPS = frozenset({"image", "companions", "coverage-badges"})
AWS_JOBS = frozenset({"aws-test", "aws-audit"})


def job_result(name: str, row: object) -> str:
    if not isinstance(row, dict):
        raise ValueError(f"{name} must be a job object")
    result = row.get("result")
    if not isinstance(result, str):
        raise ValueError(f"{name} has a non-string result")
    return result


def results(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or not value:
        raise ValueError("expected a nonempty object")
    found: dict[str, str] = {}
    for name, row in value.items():
        found[name] = job_result(name, row)
    return found


def allowed_skips(event: str, changes: object) -> frozenset[str]:
    # Push audits run independently of Release. A PR needs positive evidence to skip AWS.
    outputs = changes.get("outputs") if isinstance(changes, dict) else None
    if event == "push":
        return ALLOWED_SKIPS | AWS_JOBS
    if event == "pull_request" and isinstance(outputs, dict) and outputs.get("aws") == "false":
        return ALLOWED_SKIPS | (AWS_JOBS if outputs.get("aws_test") == "false" else {"aws-audit"})
    return ALLOWED_SKIPS


def main() -> int:
    try:
        raw = json.loads(os.environ.get("NEEDS_JSON", ""))
        needs = results(raw)
    except ValueError as error:
        print(f"Invalid CI needs: {error}", file=sys.stderr)
        return 1
    skips = allowed_skips(os.environ.get("GITHUB_EVENT_NAME", ""), raw.get("changes"))
    failed = [
        name
        for name, result in needs.items()
        if result != "success" and not (result == "skipped" and name in skips)
    ]
    for name in failed:
        print(f"CI job {name}: {needs[name]!r} is not an allowed result", file=sys.stderr)
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
