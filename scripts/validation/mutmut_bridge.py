"""Seed pinned Mutmut from native coverage: Mutmut's own stats miss ordinary child calls."""

from __future__ import annotations

import argparse
import ast
import json
import math
from importlib.metadata import version
from pathlib import Path
from typing import Literal

from mutmut import configuration, stats
from mutmut.state import reset_state, state
from mutmut.utils.format_utils import get_mutant_name, make_mutant_key
from scripts.validation.mutation_coverage import (
    SHARDS,
    context_tests,
    identity,
    line_contexts,
    merge,
    read_fragment,
)

MUTMUT_VERSION = "3.10.0"
type Domain = Literal["unit", "selftest", "fixture"]
type LineContexts = dict[str, list[str]]


def fresh_stats_path() -> Path:
    if version("mutmut") != MUTMUT_VERSION:
        raise ValueError(
            f"Mutmut bridge requires {MUTMUT_VERSION}; verify its private stats format"
        )
    path = configuration.get_mutants_dir() / "mutmut-stats.json"
    if path.parent.exists() and any(path.parent.iterdir()):
        raise ValueError("The bridge requires a fresh Mutmut directory")
    return path


def write_stats(routes: dict[str, set[str]], durations: dict[str, float]) -> Path:
    path = fresh_stats_path()
    if not durations or any(not math.isfinite(delay) or delay < 0 for delay in durations.values()):
        raise ValueError("A clean pytest pool with finite nonnegative durations is required")

    reset_state()
    report = state()
    report.duration_by_test.update(durations)
    for function, nodes in sorted(routes.items()):
        if selected := nodes & durations.keys():
            report.tests_by_mangled_function_name[function] = selected
    path.parent.mkdir(parents=True, exist_ok=True)
    stats.save_stats()
    return path


def owner_body(tree: ast.Module, owner: str) -> list[ast.stmt]:
    if not owner:
        return tree.body
    matches = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner]
    if len(matches) != 1:
        raise ValueError(f"Expected one top-level class named {owner}")
    return matches[0].body


def function_bounds(source: bytes, qualified_name: str) -> tuple[int, int]:
    owner, _, name = qualified_name.rpartition(".")
    candidates = [
        node
        for node in owner_body(ast.parse(source), owner)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    ]
    if len(candidates) != 1:
        raise ValueError(f"Expected one source definition for {qualified_name}")
    function = candidates[0]
    end = function.end_lineno
    if end is None:
        raise ValueError(f"Missing source end line for {qualified_name}")
    # Definition and decorator execution alone does not establish that the function ran.
    return function.body[0].lineno, end


def covered_nodes(
    lines: LineContexts,
    bounds: tuple[int, int],
    *,
    pool: set[str],
    fixture: bool,
) -> set[str]:
    contexts = line_contexts(lines, *bounds)
    if not contexts:
        return set()
    # Persistent server processes retain the starting test's static context; they serve later tests.
    if fixture or any(not context.endswith("|run") for context in contexts):
        return pool
    return set(context_tests(contexts)) & pool


def package_source(file: str, package: Path) -> Path:
    path = Path(file)
    if path.is_absolute() or ".." in path.parts or path.suffix != ".py":
        raise ValueError(f"Expected a repository-relative Python source file: {file}")
    path = path.relative_to(package)
    if not path.is_relative_to("src"):
        raise ValueError(f"Expected a Python source file under {package / 'src'}: {file}")
    return path


def function_key(file: str, package: Path, qualified_name: str) -> str:
    owner, _, name = qualified_name.rpartition(".")
    return get_mutant_name(package_source(file, package), make_mutant_key(name, owner))


def pool_routes(
    root: Path,
    package: Path,
    domain: Domain,
    mapping: dict[str, LineContexts],
    targets: list[tuple[str, str]],
    pool: set[str],
) -> dict[str, set[str]]:
    prefixes = {"unit": "", "selftest": "acceptance/", "fixture": "acceptance/"}
    test_prefix = prefixes[domain] if package == Path(".") else ""
    coverage_nodes = {node.removeprefix(test_prefix) for node in pool}
    routes = {}
    for file, qualified_name in targets:
        key = function_key(file, package, qualified_name)
        bounds = function_bounds((root / file).read_bytes(), qualified_name)
        nodes = covered_nodes(
            mapping.get(file, {}), bounds, pool=coverage_nodes, fixture=domain == "fixture"
        )
        routes[key] = {test_prefix + node for node in nodes}
    return routes


def domain_shards(domain: Domain) -> set[str]:
    total = SHARDS[domain]
    return {f"{index}/{total}" for index in range(1, total + 1)}


def load_pool(
    root: Path, domain: Domain, fragments: list[Path], *, named_shards: bool = False
) -> dict[str, LineContexts]:
    expected = identity(root)
    seen = set()
    lines: dict[str, LineContexts] = {}
    for path in fragments:
        fragment = read_fragment(path, expected)
        if fragment["domain"] != domain or fragment["shard"] in seen:
            raise ValueError(f"Unexpected or duplicate {domain} coverage fragment: {path}")
        if named_shards and path.stem != f"{domain}-{fragment['shard'].replace('/', '-')}":
            raise ValueError(f"Coverage artifact name does not match its shard: {path}")
        seen.add(fragment["shard"])
        merge(lines, fragment["mapping"])
    if seen != domain_shards(domain):
        raise ValueError(f"Incomplete coverage shards for {domain}")
    return lines


def read_roster(path: Path) -> dict[str, float]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f"Invalid baseline timings: {path}")
    durations: dict[str, float] = {}
    for node, elapsed in value.items():
        context_tests({f"{node}|run"})
        if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError(f"Invalid baseline duration for {node}: {path}")
        durations[node] = elapsed
    return durations


def load_baseline(
    root: Path, domain: Domain, directory: Path
) -> tuple[dict[str, LineContexts], dict[str, float]]:
    expected = {
        directory / f"{domain}-{shard.replace('/', '-')}.{suffix}"
        for shard in domain_shards(domain)
        for suffix in ("json", "roster")
    }
    coverage = sorted(directory.glob(f"{domain}-*.json"))
    rosters = sorted(directory.glob(f"{domain}-*.roster"))
    if set(coverage) | set(rosters) != expected:
        raise ValueError(f"Incomplete named baseline shards for {domain}")
    mapping = load_pool(root, domain, coverage, named_shards=True)
    durations: dict[str, float] = {}
    for path in rosters:
        shard = read_roster(path)
        if durations.keys() & shard.keys():
            raise ValueError(f"Duplicate baseline node in {path}")
        durations.update(shard)
    return mapping, durations


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, required=True, help="Checkout the native coverage measured"
    )
    parser.add_argument("--package", choices=(".", "acceptance"), required=True)
    parser.add_argument("--domain", choices=SHARDS, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--coverage", action="append", type=Path)
    source.add_argument("--baseline-dir", type=Path)
    parser.add_argument("--durations", type=Path, help="Clean pytest node times, in JSON")
    parser.add_argument(
        "--function", action="append", nargs=2, metavar=("FILE", "QUALNAME"), required=True
    )
    args = parser.parse_args()
    root = args.root.resolve()
    if args.baseline_dir is not None:
        if args.durations is not None:
            parser.error("--baseline-dir already supplies the baseline durations")
        mapping, durations = load_baseline(root, args.domain, args.baseline_dir)
    else:
        if args.durations is None:
            parser.error("--coverage requires --durations")
        durations = read_roster(args.durations)
        mapping = load_pool(root, args.domain, args.coverage)
    routes = pool_routes(
        root, Path(args.package), args.domain, mapping, args.function, set(durations)
    )
    print(write_stats(routes, durations))


if __name__ == "__main__":
    main()
