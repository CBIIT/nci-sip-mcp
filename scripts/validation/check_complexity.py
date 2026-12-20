#!/usr/bin/env python3
"""Enforce cyclomatic complexity and physical module/function length limits.

The count is radon's cyclomatic complexity, with assertions left out. Every
function and method is checked on its own, wherever it is defined: a function or a
class nested in another has its own count, and a class has none.

    python scripts/validation/check_complexity.py [path ...]

Without arguments the source packages, scripts, tests, acceptance suite and test support
are checked for complexity. Only Python files under src, scripts and acceptance/src are
checked for length. Run from the repository root.
"""

import ast
import sys
from collections.abc import Iterator
from os.path import abspath
from pathlib import Path

from radon.visitors import ComplexityVisitor

Function = ast.FunctionDef | ast.AsyncFunctionDef

THRESHOLD = 8
DEFAULT_PATHS = ("src", "scripts", "tests", "acceptance", "test_support")
LENGTH_PATHS = (Path("src"), Path("scripts"), Path("acceptance/src"))
MODULE_LIMIT = 1200
FUNCTION_LIMIT = 130
# #1340: freeze these two modules at their measured sizes until they fit MODULE_LIMIT.
MODULE_EXCEPTIONS = {
    Path("acceptance/src/nci_sip_acceptance/craft.py"): 1763,
    Path("src/nci_sip_mcp/content.py"): 1323,
}


def _raise_walk_error(error: OSError) -> None:
    raise error


def _directory_python_files(path: Path) -> list[Path]:
    return sorted(
        directory / name
        for directory, _, filenames in path.walk(on_error=_raise_walk_error)
        for name in filenames
        if name.endswith(".py")
    )


def python_files(paths: list[str]) -> list[Path]:
    """The Python files named by the paths or below them; the default paths if none is given."""

    files: list[Path] = []
    for path in map(Path, paths or DEFAULT_PATHS):
        files += _directory_python_files(path) if path.is_dir() else [path]
    return files


def _functions(node: ast.AST, scope: str = "") -> Iterator[tuple[str, Function]]:
    """Every function below the node with its qualified name, wherever it is defined."""

    for child in ast.iter_child_nodes(node):
        if isinstance(child, Function | ast.ClassDef):
            name = scope + child.name
            if isinstance(child, Function):
                yield name, child
            yield from _functions(child, f"{name}.")
        else:
            yield from _functions(child, scope)


def _module_limit(path: Path) -> int | None:
    # Normalize CLI spellings without following links to another path's exception.
    relative = Path(abspath(path)).relative_to(Path.cwd(), walk_up=True)
    if path.suffix == ".py" and any(relative.is_relative_to(root) for root in LENGTH_PATHS):
        return MODULE_EXCEPTIONS.get(relative, MODULE_LIMIT)
    return None


def _function_length(function: Function) -> int:
    if function.end_lineno is None:
        raise ValueError("Missing end line for a parsed function")
    return function.end_lineno - function.lineno + 1


def _module_violations(path: Path, source: str, limit: int | None) -> list[str]:
    lines = source.count("\n") + bool(source and not source.endswith("\n"))
    if limit is not None and lines > limit:
        return [f"{path}: module has {lines} physical lines (limit {limit})"]
    return []


def _findings(path: Path) -> tuple[list[str], list[str]]:
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as error:
        # SyntaxError's string uses only the basename, which can be ambiguous in this scan.
        raise ValueError(f"{path}:{error.lineno or 1}: {error.msg}") from error
    limit = _module_limit(path)
    lengths = _module_violations(path, source, limit)
    complexities = []
    for name, function in _functions(tree):
        # radon counts a function without the functions and classes defined in it.
        complexity = ComplexityVisitor.from_ast(function, no_assert=True).functions[0].complexity
        if complexity >= THRESHOLD:
            complexities.append(f"{path}:{function.lineno}: {name} has complexity {complexity}")
        if limit is not None and (length := _function_length(function)) > FUNCTION_LIMIT:
            lengths.append(
                f"{path}:{function.lineno}: {name} has {length} physical lines "
                f"(limit {FUNCTION_LIMIT})"
            )
    return complexities, lengths


def violations(path: Path) -> list[str]:
    """Report each exceeded limit; a module exception changes only its module limit."""

    complexities, lengths = _findings(path)
    return complexities + lengths


def _scan_paths(arguments: list[str]) -> list[Path]:
    paths = python_files(arguments)
    if not arguments:
        for root in LENGTH_PATHS:
            if not any(path.suffix == ".py" and path.is_relative_to(root) for path in paths):
                raise ValueError(f"{root}: no Python files")
    if not paths:
        raise ValueError("No Python files in the requested scope")
    return paths


def main(arguments: list[str]) -> int:
    complexities = []
    lengths = []
    try:
        for path in _scan_paths(arguments):
            complexity_findings, length_findings = _findings(path)
            complexities.extend(complexity_findings)
            lengths.extend(length_findings)
    except (OSError, ValueError) as error:
        print(f"Cannot scan Python files: {error}", file=sys.stderr)
        return 1
    if complexities:
        print(f"Cyclomatic complexity of {THRESHOLD} or more:")
        print("\n".join(complexities))
        print("Split the function: extract a helper, use a table, or return early.")
    if lengths:
        print("Physical length limits exceeded:")
        print("\n".join(lengths))
    return int(bool(complexities or lengths))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
