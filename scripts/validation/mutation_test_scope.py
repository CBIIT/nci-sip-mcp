"""Changed test identities from committed Git hunks, shared across coverage domains.

Isolation is syntactic: new explicit imports and pure bindings are not dependency or
import-side-effect analysis. Callers must retain baselines for ambient compatibility.
"""

from __future__ import annotations

import ast
import builtins
from copy import copy
from pathlib import Path

from scripts.validation.mutation_source import git, hunks

TEST_ROOTS = ("tests/", "acceptance/tests/", "acceptance/selftests/")
DOMAIN_PREFIXES = {"unit": "", "selftest": "acceptance/", "fixture": "acceptance/"}
BUILTIN_NAMES = frozenset(dir(builtins))
COLLECTION_NAMES = frozenset({"pytest_plugins", "pytestmark", "__test__", "__getattr__", "__dir__"})


def canonical_test(domain: str, node: str) -> str:
    """Use repository paths and one function identity for every parametrized case."""
    owner, separator, function = node.rpartition("::")
    normalized = owner + separator + function.split("[", 1)[0] if separator else node
    prefix = DOMAIN_PREFIXES[domain]
    return normalized if not prefix or normalized.startswith(prefix) else prefix + normalized


def changed_tests(root: Path, base: str, head: str) -> set[str]:
    """Return surviving tests whose definitions or shared setup changed since merge base."""
    merge_base = git(root, "merge-base", base, head).strip()
    diff = git(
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
        *TEST_ROOTS,
    )
    files: set[str] = set()
    for item in hunks(diff):
        if item.file.startswith(TEST_ROOTS) and item.file.endswith(".py"):
            files.add(item.file)
    changed: set[str] = set()
    for file in sorted(files):
        changed.update(_changed_file(root, merge_base, head, file))
    return changed


def _test_name(node: ast.stmt) -> str | None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
        return node.name
    return None


def _test_definitions(tree: ast.Module | ast.ClassDef, scope: str) -> dict[str, str]:
    definitions: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            definitions.update(_test_definitions(node, f"{scope}::{node.name}"))
        elif (name := _test_name(node)) is not None:
            # A nested helper belongs to its outer test, not to a separate collection node.
            definitions[f"{scope}::{name}"] = ast.dump(node)
    return definitions


def _test_classes(definitions: dict[str, str]) -> set[str]:
    classes: set[str] = set()
    for node in definitions:
        parts = node.split("::")
        classes.update("::".join(parts[:count]) for count in range(2, len(parts)))
    return classes


def _shared_setup(
    tree: ast.Module | ast.ClassDef, scope: str, test_classes: set[str]
) -> dict[str, str]:
    setup: dict[str, str] = {}
    body: list[ast.stmt] = []
    for node in tree.body:
        if _test_name(node) is not None:
            continue
        if isinstance(node, ast.ClassDef):
            name = f"{scope}::{node.name}"
            setup.update(_shared_setup(node, name, test_classes))
            if name in test_classes:
                continue
        body.append(node)
    if isinstance(tree, ast.Module):
        # Type-ignore line numbers shift when tests move but do not change runtime setup.
        return {**setup, scope: ast.dump(ast.Module(body=body, type_ignores=[]))}
    shared = copy(tree)
    shared.body = body
    setup[scope] = ast.dump(shared)
    return setup


def _source_tree(root: Path, ref: str, file: str) -> ast.Module:
    source = (
        git(root, "show", f"{ref}:{file}")
        if git(root, "ls-tree", "--name-only", ref, "--", file).strip()
        else ""
    )
    return ast.parse(source)


def _bound_names(node: ast.AST) -> set[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        return {node.id}
    if isinstance(node, ast.alias):
        return {node.asname or node.name.split(".", 1)[0]}
    return set()


def _dynamic_globals(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in (
            {"globals", "locals", "vars", "dir", "eval", "exec"} | COLLECTION_NAMES
        ):
            return True
        if isinstance(node, ast.Attribute) and node.attr == "__dict__":
            return True
    return False


def _literal_value(node: ast.expr) -> bool:
    try:
        ast.literal_eval(node)
    except ValueError, TypeError:
        return False
    return True


def _safe_default(node: ast.expr | None, known: set[str]) -> bool:
    if node is None:
        return True
    return _literal_value(node) or (isinstance(node, ast.Name) and node.id in known)


def _import_bindings(node: ast.Import | ast.ImportFrom) -> set[str]:
    return set().union(*(_bound_names(alias) for alias in node.names))


def _pure_names(node: ast.stmt, known: set[str]) -> set[str]:
    match node:
        case (
            ast.FunctionDef(name=name, decorator_list=[], args=args)
            | ast.AsyncFunctionDef(name=name, decorator_list=[], args=args)
        ):
            return (
                {name}
                if all(_safe_default(value, known) for value in (*args.defaults, *args.kw_defaults))
                else set()
            )
        case ast.Assign(targets=[ast.Name(id=name)], value=value):
            return {name} if _literal_value(value) else set()
        case ast.Import() | ast.ImportFrom():
            return _import_bindings(node)
    return set()


def _ignore_new_binding(node: ast.stmt, previous: set[str], known: set[str]) -> bool:
    names = _pure_names(node, known)
    # Process declarations in order so a helper may safely default to an earlier literal.
    known.update(names)
    return (
        bool(names)
        and names.isdisjoint(previous)
        and names.isdisjoint(BUILTIN_NAMES)
        and not any(
            name.startswith("pytest_") or name in COLLECTION_NAMES | {"*"} for name in names
        )
    )


def _without_isolated_additions(current: ast.Module, previous: ast.Module) -> ast.Module:
    bindings = set().union(*(_bound_names(node) for node in ast.walk(previous)))
    if "*" in bindings or _dynamic_globals(previous) or _dynamic_globals(current):
        return current
    known = bindings | BUILTIN_NAMES
    shared = copy(current)
    shared.body = [node for node in current.body if not _ignore_new_binding(node, bindings, known)]
    return shared


def _changed_file(root: Path, base: str, head: str, file: str) -> set[str]:
    current_tree = _source_tree(root, head, file)
    previous_tree = _source_tree(root, base, file)
    current = _test_definitions(current_tree, file)
    previous = _test_definitions(previous_tree, file)
    changed = {node for node, definition in current.items() if previous.get(node) != definition}
    # Ignore test-bearing classes in their parent's setup in both revisions, even when
    # all their tests were removed. Their own setup changes select only their methods.
    test_classes = _test_classes(current) | _test_classes(previous)
    current_setup = _shared_setup(
        _without_isolated_additions(current_tree, previous_tree), file, test_classes
    )
    previous_setup = _shared_setup(previous_tree, file, test_classes)
    for scope, setup in current_setup.items():
        if previous_setup.get(scope) != setup:
            changed.update(node for node in current if node.startswith(f"{scope}::"))
    return changed
