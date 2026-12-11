"""Read exact old and new ranges from a zero-context Git diff."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(  # noqa: S603 - fixed git subcommands, refs are arguments
        ["git", "-C", str(root), *args],  # noqa: S607
        text=True,
        stderr=subprocess.PIPE,
    )


def patch_between(root: Path, base: str, head: str, roots: tuple[str, ...]) -> tuple[str, str]:
    merge_base = git(root, "merge-base", base, head).strip()
    patch = git(
        root,
        "-c",
        "core.quotepath=off",
        "diff",
        "--no-ext-diff",
        "--unified=0",
        "--no-renames",
        merge_base,
        head,
        "--",
        *roots,
    )
    return merge_base, patch


@dataclass(frozen=True, slots=True)
class Hunk:
    """Changed lines, including a deletion whose new-side range is empty."""

    file: str
    old_start: int
    old_count: int
    start: int
    count: int
    removed: tuple[str, ...]
    added: tuple[str, ...]


def hunk_body(lines: Iterator[str], count: int) -> list[str]:
    body: list[str] = []
    while len(body) < count and (line := next(lines, None)) is not None:
        if not line.startswith("\\"):
            body.append(line)
    return body


def hunk_header(line: str) -> tuple[int, int, int, int]:
    match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
    if not match:
        raise ValueError(f"Unparseable hunk header: {line}")
    return int(match[1]), int(match[2] or 1), int(match[3]), int(match[4] or 1)


def file_name(line: str, name: str) -> str:
    if line.startswith("diff --git"):
        return ""
    if line.startswith("+++ /dev/null"):
        return "/dev/null"
    # git appends a tab to the name when the path contains a space.
    return line[6:].removesuffix("\t") if line.startswith("+++ b/") else name


def hunks(diff: str) -> Iterator[Hunk]:
    name = ""
    lines = iter(diff.split("\n"))
    for line in lines:
        name = file_name(line, name)
        if line.startswith("@@"):
            yield read_hunk(line, name, lines)


def read_hunk(line: str, name: str, lines: Iterator[str]) -> Hunk:
    old_start, old_count, start, count = hunk_header(line)
    if not name:
        raise ValueError(f"Hunk without a file name: {line}")
    body = hunk_body(lines, old_count + count)
    removed = tuple(item[1:] for item in body if item.startswith("-"))
    added = tuple(item[1:] for item in body if item.startswith("+"))
    return Hunk(name, old_start, old_count, start, count, removed, added)
