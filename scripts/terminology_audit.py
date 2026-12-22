"""Keep the one reviewed Git pin out of registry-only auditing and verify its upstream CI."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from nci_sip_mcp import terminology_pin

UPSTREAM = "repos/hniedner/terminology-semantic-index"


def prepare_export(source: Path, target: Path) -> None:
    approved = terminology_pin.requirement(terminology_pin.read_commit())
    lines = source.read_text(encoding="utf-8").splitlines()
    if lines.count(approved) > 1:
        raise ValueError("Duplicate terminology index pin in the audit export")
    if approved in lines:
        print(
            "Excluding the reviewed terminology index Git pin (no base requirements)",
            file=sys.stderr,
        )
    target.write_text(
        "".join(
            line.partition(";")[0] + "\n"
            for line in lines
            if line not in {approved, "-e ./acceptance"}
        ),
        encoding="utf-8",
    )


def _github(path: str) -> dict:
    executable = shutil.which("gh")
    if executable is None:
        raise ValueError("GitHub CLI is required to verify the terminology pin")
    response = subprocess.run(  # noqa: S603 - fixed GitHub API calls, validated commit part
        [executable, "api", path], check=True, capture_output=True, text=True
    )
    value = json.loads(response.stdout)
    if not isinstance(value, dict):
        raise ValueError("Expected a GitHub API object for the terminology pin")
    return value


def verify_upstream() -> None:
    commit = terminology_pin.read_commit()
    comparison = _github(f"{UPSTREAM}/compare/{commit}...main")
    if comparison.get("status") not in {"identical", "ahead"}:
        raise ValueError("The terminology index pin is not reachable from upstream main")
    evidence = _github(
        f"{UPSTREAM}/actions/workflows/ci.yml/runs?head_sha={commit}&branch=main&event=push&per_page=1"
    )
    runs = evidence.get("workflow_runs")
    if not isinstance(runs, list) or not runs or not _success(runs[0], commit):
        raise ValueError("The terminology index pin has no successful main CI run")
    print(f"Reviewed terminology index {commit}: {runs[0]['html_url']}")


def _success(run: object, commit: str) -> bool:
    return isinstance(run, dict) and all(
        run.get(key) == value
        for key, value in {
            "head_sha": commit,
            "head_branch": "main",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
        }.items()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare-export")
    prepare.add_argument("source", type=Path)
    prepare.add_argument("target", type=Path)
    commands.add_parser("verify-upstream")
    args = parser.parse_args()
    if args.command == "prepare-export":
        prepare_export(args.source, args.target)
    else:
        verify_upstream()


if __name__ == "__main__":
    main()
