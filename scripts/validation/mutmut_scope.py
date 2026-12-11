"""Select surviving Mutmut function owners touched by a committed diff."""

from __future__ import annotations

import argparse
import ast
import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TypedDict

from scripts.validation.mutation_diff import Hunk, git, hunks, patch_between

ROOTS = ("src/", "acceptance/src/")
type Function = ast.FunctionDef | ast.AsyncFunctionDef


class FileScope(TypedDict):
    file: str
    functions: list[str]


class Scope(TypedDict):
    base: str
    head: str
    files: list[FileScope]


def definitions(statements: list[ast.stmt], prefix: str = "") -> Iterator[tuple[str, Function]]:
    for node in statements:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node
        elif not prefix and isinstance(node, ast.ClassDef):
            yield from definitions(node.body, node.name + ".")


def intersects(node: Function, changes: list[range]) -> bool:
    start = min((node.lineno, *(decorator.lineno for decorator in node.decorator_list)))
    end = node.end_lineno
    if end is None:
        raise ValueError(f"Missing source end line for {node.name}")
    return any(lines and start < lines.stop and lines.start <= end for lines in changes)


def touched(nodes: Iterable[tuple[str, Function]], changes: list[range]) -> set[str]:
    return {name for name, node in nodes if intersects(node, changes)}


def module_scope(root: Path, base: str, head: str, file: str, patches: list[Hunk]) -> FileScope:
    head_ranges = [range(patch.start, patch.start + patch.count) for patch in patches]
    current = list(definitions(ast.parse(git(root, "show", f"{head}:{file}"), filename=file).body))
    selected = touched(current, head_ranges)

    # Only the old AST can identify the owner of removed lines. A completely removed
    # definition has no surviving Mutmut key; the next function is not its replacement.
    old_ranges = [range(patch.old_start, patch.old_start + patch.old_count) for patch in patches]
    if any(old_ranges):
        previous = ast.parse(git(root, "show", f"{base}:{file}"), filename=file)
        removed = touched(definitions(previous.body), old_ranges)
        selected.update(removed.intersection(name for name, _ in current))
    return {"file": file, "functions": sorted(selected)}


def function_scope(root: Path, base: str, head: str) -> Scope:
    base = git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
    head = git(root, "rev-parse", "--verify", "--end-of-options", f"{head}^{{commit}}").strip()
    merge_base, patch = patch_between(root, base, head, ROOTS)
    files: dict[str, list[Hunk]] = {}
    for change in hunks(patch):
        if change.file.endswith(".py"):
            files.setdefault(change.file, []).append(change)
    return {
        "base": merge_base,
        "head": head,
        "files": [
            module_scope(root, merge_base, head, name, files[name]) for name in sorted(files)
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    print(json.dumps(function_scope(args.root.resolve(), args.base, args.head)))


if __name__ == "__main__":
    main()
