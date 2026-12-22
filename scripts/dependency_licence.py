"""Require licences for graph additions and changes to the first-party Git pin."""

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from urllib.parse import parse_qs

PACKAGE = "terminology-semantic-index"
UPSTREAM = f"hniedner/{PACKAGE}"
ORIGIN = f"https://github.com/{UPSTREAM}"
PROJECT = "pyproject.toml"
RECORD = "src/nci_sip_mcp/terminology-index.toml"
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
TERMINOLOGY_REQUIREMENT = re.compile(
    r"\s*terminology[-_.]+semantic[-_.]+index(?![a-z0-9._-])", re.IGNORECASE | re.ASCII
)
UNKNOWN = "Dependency Review did not establish a licence for every graph-reported addition."
FIRST_PARTY_ROW = {
    "change_type": "added",
    "manifest": PROJECT,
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


def _declares_terminology(entry: object) -> bool:
    if not isinstance(entry, str):  # PEP 735 include tables refer to groups checked separately.
        return False
    requirement = entry.lstrip().removeprefix("-e ")
    if TERMINOLOGY_REQUIREMENT.match(requirement):
        return True
    # PDM's editable URL syntax can name the distribution in its egg fragment.
    names = parse_qs(requirement.partition("#")[2]).get("egg", [])
    return any(map(TERMINOLOGY_REQUIREMENT.match, names))


def _require_no_terminology(entries: object, location: str, role: str) -> None:
    if not isinstance(entries, list):
        raise ValueError(f"Expected a requirement list in {location} for licence evidence.")
    if any(map(_declares_terminology, entries)):
        raise ValueError(
            f"The {role} declares {PACKAGE} in {location}; only project.dependencies is allowed."
        )


def _check_dependency_placement(metadata: dict, project: dict, role: str) -> None:
    _require_no_terminology(
        metadata.get("build-system", {}).get("requires", []), "build-system.requires", role
    )
    for location, groups in (
        ("project.optional-dependencies", project.get("optional-dependencies", {})),
        ("dependency-groups", metadata.get("dependency-groups", {})),
        (
            "tool.pdm.dev-dependencies",
            metadata.get("tool", {}).get("pdm", {}).get("dev-dependencies", {}),
        ),
    ):
        if not isinstance(groups, dict):
            raise ValueError(f"Expected a dependency table in {location} for licence evidence.")
        for name, entries in groups.items():
            _require_no_terminology(entries, f"{location}.{name}", role)


def _root_requirements(revision: str, role: str) -> list[str]:
    metadata = tomllib.loads(_run("git", "show", f"{revision}:{PROJECT}"))
    project = metadata.get("project", {})
    if not isinstance(project, dict):
        raise ValueError("Expected a root project table for licence evidence.")
    _check_dependency_placement(metadata, project, role)
    requirements = project.get("dependencies", [])
    if not isinstance(requirements, list) or not all(
        isinstance(item, str) for item in requirements
    ):
        raise ValueError("Expected a root runtime requirement list for licence evidence.")
    return requirements


def _packaged_pin(revision: str, role: str) -> str | None:
    files = _run("git", "ls-tree", "--name-only", revision, "--", PROJECT, RECORD).splitlines()
    requirements = _root_requirements(revision, role) if PROJECT in files else []
    if RECORD not in files:
        if any(map(_declares_terminology, requirements)):
            raise ValueError(
                f"The {role}'s terminology root runtime requirement has no packaged Git pin."
            )
        return None
    record = tomllib.loads(_run("git", "show", f"{revision}:{RECORD}"))
    commit = _full_commit(record.get("commit"))
    if record.get("repository") != ORIGIN:
        raise ValueError(f"The {role}'s packaged pin does not name the canonical origin.")
    if requirements != [f"{PACKAGE} @ git+{ORIGIN}@{commit}"]:
        raise ValueError(
            f"The {role}'s root runtime requirement does not match the packaged Git pin."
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


def _needs_recognition(graph: list[object], unlicensed: list[object]) -> bool:
    if not unlicensed:
        return False
    if len(unlicensed) != 1 or not _first_party_row(unlicensed[0]):
        raise ValueError(UNKNOWN)
    if sum(map(_first_party_row, graph)) != 1:
        raise ValueError(UNKNOWN)
    return True


def review(base: str, head: str, changes: object, invalid: object) -> None:
    """Verify pin changes even when Dependency Review reports no graph addition."""
    _full_commit(base)
    _full_commit(head)
    graph = _report_graph(base, head, changes)
    recognize = _needs_recognition(graph, _unlicensed_rows(invalid))
    previous = _packaged_pin(base, "PR base")
    commit = _packaged_pin(head, "PR head")
    if commit is None:
        if recognize:
            raise ValueError(UNKNOWN)
    elif recognize or commit != previous:
        evidence = _apache_evidence(commit)
        verdict = "Recognized" if recognize else "Verified"
        print(f"{verdict} root runtime Git pin {PACKAGE}@{commit}: Apache-2.0, {evidence}")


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
