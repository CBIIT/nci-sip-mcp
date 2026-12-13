"""Changed test identities from committed Git hunks, shared across coverage domains.

Isolation is syntactic: new explicit imports and simple bindings are not dependency,
import-side-effect or dynamic namespace analysis. Callers must retain baselines for ambient
compatibility.
"""

from __future__ import annotations

import ast
import builtins
from copy import copy
from pathlib import Path

from scripts.validation.mutation_source import Mutant, git, hunks, runtime_body_spans

TEST_DIRECTORIES = {
    "unit": "tests/",
    "selftest": "acceptance/selftests/",
    "fixture": "acceptance/tests/",
}
TEST_ROOTS = tuple(TEST_DIRECTORIES.values())
DOMAIN_PREFIXES = {"unit": "", "selftest": "acceptance/", "fixture": "acceptance/"}
BUILTIN_NAMES = frozenset(dir(builtins))
COLLECTION_NAMES = frozenset(
    {
        "pytest_plugins",
        "pytestmark",
        "__test__",
        "__getattr__",
        "__dir__",
        "setup_module",
        "teardown_module",
        "setup_function",
        "teardown_function",
        "setUpModule",
        "tearDownModule",
    }
)


def canonical_test(domain: str, node: str) -> str:
    """Use repository paths and one function identity for every parametrized case."""
    owner, separator, function = node.rpartition("::")
    normalized = owner + separator + function.split("[", 1)[0] if separator else node
    return DOMAIN_PREFIXES[domain] + normalized


def module_name(file: str) -> str:
    relative = file.removeprefix("acceptance/src/").removeprefix("src/")
    return relative.removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def import_names(node: ast.Import | ast.ImportFrom) -> set[str]:
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    # ast.parse requires a module on an absolute from-import.
    assert node.module is not None  # noqa: S101 - module_imports excludes relative imports
    base = node.module
    return {base, *(f"{base}.{alias.name}" for alias in node.names)}


def direct_importers(root: Path, subjects: set[str]) -> dict[str, dict[str, list[str]]]:
    """Select whole direct-importing modules, including inherited/parametrized tests."""
    modules = {module_name(file): file for file in subjects}
    result: dict[str, dict[str, list[str]]] = {file: {} for file in subjects}
    for domain, directory in TEST_DIRECTORIES.items():
        paths = set((root / directory).rglob("test_*.py"))
        paths.update((root / directory).rglob("*_test.py"))
        for path in sorted(paths):
            file = path.relative_to(root).as_posix()
            imports = module_imports(path)
            for imported in modules.keys() & imports:
                result[modules[imported]].setdefault(domain, []).append(
                    file.removeprefix(DOMAIN_PREFIXES[domain])
                )
    return result


def module_imports(path: Path) -> set[str]:
    # Relative imports belong to the separate test packages, not production modules.
    return set().union(
        *(
            import_names(node)
            for node in ast.walk(ast.parse(path.read_bytes()))
            if isinstance(node, ast.Import)
            or (isinstance(node, ast.ImportFrom) and node.level == 0)
        )
    )


def definition_import_routes(
    root: Path, mutants: list[Mutant]
) -> dict[tuple[str, int, int], dict[str, list[str]]]:
    sites = definition_sites(root, mutants)
    importers = direct_importers(root, {file for file, _, _ in sites})
    return {site: importers[site[0]] for site in sites}


def definition_sites(root: Path, mutants: list[Mutant]) -> set[tuple[str, int, int]]:
    bodies = {
        file: runtime_body_spans((root / file).read_bytes()) for file in {m.file for m in mutants}
    }
    return {
        (m.file, m.start, m.end)
        for m in mutants
        if not any(start <= m.start and m.end <= end for start, end in bodies[m.file])
    }


def changed_selection(domain: str, selected: list[str], changed: set[str]) -> list[str]:
    """Expand module selectors to changed owners, preserving explicit parameter cases."""
    owned = {node for node in selected if canonical_test(domain, node) in changed}
    modules = {canonical_test(domain, node) for node in selected if "::" not in node}
    owned.update(
        node.removeprefix(DOMAIN_PREFIXES[domain])
        for node in changed
        if node.split("::", 1)[0] in modules
    )
    return sorted(owned)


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
        if item.file.endswith(".py"):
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
    if "*" in bindings:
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
