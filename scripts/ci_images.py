"""Select image builds and advisory enforcement from the producing change set."""

import re
import subprocess
import sys
from fnmatch import fnmatchcase

from scripts.formats import SHA1_HEX

AWS_INPUTS = "infra/aws/*"
SHARED_NONINPUTS = (
    AWS_INPUTS,
    "tests/*",
    ".github/ISSUE_TEMPLATE/*",
    ".github/PULL_REQUEST_TEMPLATE*",
    ".github/pull_request_template.md",
)
# Acceptance self-tests are archived into Admin; AGENTS is a checked site link.
# README feeds installed wheel metadata, so it is deliberately absent from both lists.
# Unknown paths deliberately match neither list: new build inputs fail safe.
NONINPUTS = {
    "image": (
        *SHARED_NONINPUTS,
        "acceptance/selftests/*",
        "AGENTS.md",
        "QUICKSTART.md",
        "CONTRIBUTING.md",
        "ARCHITECTURE.md",
        "docs/*.md",
    ),
    "companions": SHARED_NONINPUTS,
}

DEPENDENCY_PATHS = (
    "pyproject.toml",
    "pdm.lock",
    "acceptance/pyproject.toml",
    "container/requirements-amd64.txt",
    "container/companion-requirements.txt",
    "container/pdm-bootstrap-requirements.txt",
    "src/nci_sip_mcp/server-requirements.txt",
    "docs/site-assets/package.json",
    "docs/site-assets/package-lock.json",
    "Dockerfile",
    "**/Dockerfile",
    "**/Dockerfile.*",
    "**/*.Dockerfile",
)


def dependency_path(path: str) -> bool:
    return any(
        fnmatchcase(path, pattern) or fnmatchcase(path, pattern.removeprefix("**/"))
        for pattern in DEPENDENCY_PATHS
    )


def _path_output(result: subprocess.CompletedProcess[bytes]) -> list[str] | None:
    if result.returncode or (result.stdout and not result.stdout.endswith(b"\0")):
        return None
    return [
        path.decode("utf-8", errors="surrogateescape")
        for path in result.stdout.split(b"\0")
        if path
    ]


def changed_paths(base: str, head: str, event: str = "pull_request") -> list[str] | None:
    revisions = (head,) if event == "schedule" else (base, head)
    if not all(re.fullmatch(SHA1_HEX, value) for value in revisions):
        return None
    # Scheduled audits use the parent of the exact checked-out squash commit.
    start = f"{head}^1" if event == "schedule" else base
    separator = "..." if event == "pull_request" else ".."
    try:
        result = subprocess.run(  # noqa: S603 - validated SHAs, fixed Git arguments, no shell
            ["git", "diff", "--name-only", "--no-renames", "-z", f"{start}{separator}{head}", "--"],  # noqa: S607 - checkout provides Git
            capture_output=True,
            check=False,
            timeout=30,
        )
    except OSError, subprocess.TimeoutExpired:
        return None  # An unavailable diff cannot establish the dependency scope.
    return _path_output(result)


def _image_selected(event: str, paths: list[str] | None, patterns: tuple[str, ...]) -> bool:
    return (
        event != "pull_request"
        or not paths
        or any(not any(fnmatchcase(path, pattern) for pattern in patterns) for path in paths)
    )


def _changed(paths: list[str] | None, pattern: str) -> bool:
    return paths is None or any(fnmatchcase(path, pattern) for path in paths)


def _write_selection(event: str, paths: list[str] | None) -> None:
    for job, patterns in NONINPUTS.items():
        selected = _image_selected(event, paths, patterns)
        print(f"{job}={str(selected).lower()}")
    dependencies = paths is None or any(dependency_path(path) for path in paths)
    print(f"dependencies={str(dependencies).lower()}")
    aws = _changed(paths, AWS_INPUTS)
    print(f"aws={str(aws).lower()}")
    # Template tests load the server's Settings and its imports; the AWS audit does not.
    aws_test = aws or _changed(paths, "src/nci_sip_mcp/*.py")
    print(f"aws_test={str(aws_test).lower()}")


def main() -> int:
    event, base, head = sys.argv[1:]
    scoped = event in {"pull_request", "push", "schedule"}
    paths = changed_paths(base, head, event) if scoped else None
    _write_selection(event, paths)
    if scoped and paths is None:
        print(
            "::error::Git change evidence is unavailable; rerun with the full base/head history.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
