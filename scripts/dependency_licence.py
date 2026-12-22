"""Require licences for graph additions, resolving one reviewed first-party Git pin."""

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib

PACKAGE = "terminology-semantic-index"
UPSTREAM = f"hniedner/{PACKAGE}"
ORIGIN = f"https://github.com/{UPSTREAM}"
RECORD = "src/nci_sip_mcp/terminology-index.toml"
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
UNKNOWN = "Dependency Review did not establish a licence for every graph-reported addition."
FIRST_PARTY_ROW = {
    "change_type": "added",
    "manifest": "pyproject.toml",
    "ecosystem": "pip",
    "scope": "runtime",
    "name": PACKAGE,
    "package_url": f"pkg:pypi/{PACKAGE}",
    "version": "",
    "license": None,
    "source_repository_url": None,
}


def _full_commit(value: object) -> str:
    if not isinstance(value, str) or FULL_COMMIT.fullmatch(value) is None:
        raise ValueError("Licence evidence requires a full Git commit.")
    return value


def _run(tool: str, *arguments: str) -> str:
    executable = shutil.which(tool)
    if executable is None:
        raise ValueError(f"{tool} is required for licence evidence.")
    return subprocess.run(  # noqa: S603 - fixed GitHub/Git operations, validated commits, no shell
        [executable, *arguments], check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def _head_pin(head: str) -> str:
    record = tomllib.loads(_run("git", "show", f"{head}:{RECORD}"))
    project = tomllib.loads(_run("git", "show", f"{head}:pyproject.toml"))["project"]
    commit = _full_commit(record.get("commit"))
    if record.get("repository") != ORIGIN:
        raise ValueError("The PR head's packaged pin does not name the canonical origin.")
    if project.get("dependencies") != [f"{PACKAGE} @ git+{ORIGIN}@{commit}"]:
        raise ValueError(
            "The PR head's root runtime requirement does not match the packaged Git pin."
        )
    return commit


def _apache_evidence(commit: str) -> str:
    evidence = json.loads(_run("gh", "api", f"repos/{UPSTREAM}/license?ref={commit}"))
    url = f"{ORIGIN}/blob/{commit}/LICENSE"
    licence = evidence.get("license") if isinstance(evidence, dict) else None
    if not isinstance(licence, dict) or licence.get("spdx_id") != "Apache-2.0":
        raise ValueError("No Apache-2.0 licence evidence for the pinned commit.")
    if evidence.get("path") != "LICENSE" or evidence.get("html_url") != url:
        raise ValueError("Licence evidence does not name the exact pinned LICENSE file.")
    blob = _full_commit(evidence.get("sha"))
    return f"{url} (Git blob {blob})"


def _first_party_row(row: object) -> bool:
    return isinstance(row, dict) and all(
        key in row and row[key] == value for key, value in FIRST_PARTY_ROW.items()
    )


def _unlicensed_rows(invalid: object) -> list[object]:
    if not isinstance(invalid, dict) or not isinstance(invalid.get("unlicensed"), list):
        raise ValueError(UNKNOWN)
    if invalid.get("forbidden") != [] or invalid.get("unresolved") != []:
        raise ValueError("Dependency Review reported forbidden or unresolved licences.")
    return invalid["unlicensed"]


def _report_graph(base: str, head: str, changes: object) -> list[object]:
    if not isinstance(changes, list) or not all(isinstance(row, dict) for row in changes):
        raise ValueError("Expected one graph change array.")
    print(f"Reviewed {len(changes)} graph changes from {base} to {head}")
    for row in changes:
        # JSON escapes control characters in graph-supplied names and paths.
        print(
            json.dumps(
                {key: row.get(key) for key in ("change_type", "manifest", "package_url", "license")}
            )
        )
    return changes


def review(base: str, head: str, changes: object, invalid: object) -> None:
    """Keep the action's findings and recognize only the exact root Git-pin addition."""
    _full_commit(base)
    _full_commit(head)
    graph = _report_graph(base, head, changes)
    unlicensed = _unlicensed_rows(invalid)
    if not unlicensed:
        return
    if len(unlicensed) != 1 or not _first_party_row(unlicensed[0]):
        raise ValueError(UNKNOWN)
    if sum(map(_first_party_row, graph)) != 1:
        raise ValueError(UNKNOWN)
    commit = _head_pin(head)
    evidence = _apache_evidence(commit)
    print(f"Recognized root runtime Git pin {PACKAGE}@{commit}: Apache-2.0, {evidence}")


def main() -> int:
    try:
        review(
            os.environ["BASE"],
            os.environ["HEAD"],
            json.loads(os.environ["CHANGES"]),
            json.loads(os.environ["INVALID"]),
        )
    except (KeyError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Dependency licence evidence refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
