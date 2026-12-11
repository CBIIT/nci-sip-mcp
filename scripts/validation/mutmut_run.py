"""Run pinned Mutmut for one source root and one same-run pytest domain."""

from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
from contextlib import chdir
from glob import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import BinaryIO

import tomli_w
from scripts.operator_files import write_json
from scripts.validation.mutation_coverage import DOMAINS, SHARDS, identity
from scripts.validation.mutation_diff import git
from scripts.validation.mutmut_bridge import (
    MUTMUT_VERSION,
    Domain,
    load_baseline,
    package_source,
    pool_routes,
    write_stats,
)
from scripts.validation.mutmut_scope import FileScope, function_scope
from scripts.validation.mutmut_shards import balanced_keys, shard_indices
from scripts.validation.mutmut_verdict import mutant_owner, raw_exits

PACKAGES = {"core": Path("."), "acceptance": Path("acceptance")}
# Mutmut's terminal redraws start with a braille spinner and the catalogue count.
PROGRESS = re.compile(r"^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] ([0-9]+)/([0-9]+)  🎉")


def files_in_package(files: list[FileScope], package: Path) -> list[FileScope]:
    source = package / "src"
    return [
        record
        for record in files
        if record["functions"] and Path(record["file"]).is_relative_to(source)
    ]


def test_root(domain: Domain) -> Path:
    return Path("repo") / DOMAINS[domain][0]


def engine_config(domain: Domain, sources: list[str], nodes: list[str]) -> str:
    project = test_root(domain)
    return tomli_w.dumps(
        {
            "tool": {
                "mutmut": {
                    "source_paths": ["src"],
                    "only_mutate": sources,
                    "also_copy": ["repo"],
                    "use_git_change_detection": False,
                    # Collection imports must not carry a captured SDK stderr into execution.
                    "process_isolation": "forkserver",
                    "forkserver_warmup": "none",
                    "pytest_add_cli_args_test_selection": nodes,
                    "pytest_add_cli_args": [
                        "-n",
                        "0",
                        "--no-cov",
                        "-p",
                        "scripts.validation.mutmut_pytest",
                        f"--mutmut-test-cwd={project}",
                        "-c",
                        str(project / "pyproject.toml"),
                    ],
                }
            }
        }
    )


def engine_environment(project: Path, domain: Domain) -> dict[str, str]:
    mutants = project / "mutants"
    repo = mutants / "repo"
    peer_paths = (repo / "src", repo / "acceptance/src", repo)
    paths = tuple(dict.fromkeys(((mutants / "src").resolve(), *peer_paths)))
    # Python caches missing PYTHONPATH entries before Mutmut copies in the tree.
    for path in paths:
        path.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.pop("SELFTEST_SHARD", None)
    env["PYTEST_ADDOPTS"] = ""
    tooling = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = os.pathsep.join(map(str, (*paths, tooling)))
    if domain == "fixture":
        env.update(
            NCI_SIP_ACCEPTANCE_MODE="fixture",
            NCI_SIP_ACCEPTANCE_REGISTRY_RELEASE="required",
            NCI_SIP_ACCEPTANCE_SECURITY_SERVER=f"python {repo / 'scripts/permissions_fixture.py'}",
            NCI_SIP_ACCEPTANCE_PREPARE=(
                'nci-sip-mcp index-sample $(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")'
            ),
        )
    return env


def function_targets(files: list[FileScope]) -> list[tuple[str, str]]:
    return [(record["file"], name) for record in files for name in record["functions"]]


def engine_inputs(
    root: Path, package: Path, domain: Domain, coverage: Path, files: list[FileScope]
) -> tuple[dict[str, set[str]], dict[str, float]]:
    mapping, durations = load_baseline(root, domain, coverage)
    bridge_prefix = "acceptance/" if package == Path(".") and domain != "unit" else ""
    prefix = f"{test_root(domain).as_posix()}/"
    renamed = {bridge_prefix + node: prefix + node for node in durations}
    routes = pool_routes(root, package, domain, mapping, function_targets(files), set(renamed))
    selected: set[str] = set().union(*routes.values())
    return (
        {key: set(map(renamed.__getitem__, tests)) for key, tests in routes.items()},
        {renamed[node]: durations[node.removeprefix(bridge_prefix)] for node in selected},
    )


def stream_engine(descriptor: int, log: BinaryIO) -> None:
    started = monotonic()
    pending = b""
    previous = None
    # Use a pipe read because Mutmut flushes redraws without writing a newline. The
    # progress marker allows a complete count to be emitted before the next redraw.
    while chunk := os.read(descriptor, io.DEFAULT_BUFFER_SIZE):
        log.write(chunk)
        log.flush()
        frames = re.split(rb"[\r\n]", pending + chunk)
        pending = frames[-1]
        for frame in frames:
            match = PROGRESS.match(frame.decode("utf-8", errors="replace"))
            if match is not None and match.groups() != previous:
                previous = match.groups()
                done, total = map(int, previous)
                rate = done / (monotonic() - started)
                print(f"Mutmut progress: {done}/{total} ({rate:.2f} mutants/s)", flush=True)


def execute_engine(project: Path, domain: Domain, evidence: Path, patterns: list[str]) -> None:
    executable = Path(sys.executable).with_name("mutmut")
    environment = engine_environment(project, domain) | {
        "NCI_SIP_MUTMUT_TEST_EVIDENCE": str(evidence / "failures"),
    }
    command = [executable, "run", "--max-children", "2", *patterns]
    with (
        (evidence / "mutmut.log").open("wb") as log,
        subprocess.Popen(  # noqa: S603 - installed entry point, fixed args, owned working copy
            command,
            cwd=project,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as process,
    ):
        assert process.stdout is not None  # noqa: S101 - Popen was created with a stdout pipe.
        try:
            stream_engine(process.stdout.fileno(), log)
        except BaseException:
            process.kill()
            raise
        if status := process.wait():
            raise subprocess.CalledProcessError(status, command)


def furnish_source(project: Path, repo: Path, package: Path) -> None:
    source = repo / package / "src"
    shutil.copytree(source, project / "src")
    if package == Path("acceptance"):
        # Mutmut copies also_copy after source, so don't overlay its acceptance mutations.
        shutil.rmtree(source)
        # Keep src/ engine keys but import acceptance at its furnished checkout depth.
        target = project / "mutants/repo/acceptance/src"
        target.mkdir(parents=True)
        (project / "mutants/src").symlink_to("repo/acceptance/src", target_is_directory=True)


def shard_keys(
    project: Path,
    sources: list[Path],
    routes: dict[str, set[str]],
    durations: dict[str, float],
    count: int,
) -> list[list[str]]:
    # Stock Mutmut generates this same full-file catalogue before applying its name filter.
    from mutmut.__main__ import create_file_mutants  # noqa: PLC0415 - engine only; not verdict

    costs = {owner: sum(durations[node] for node in nodes) for owner, nodes in routes.items()}
    weights = {}
    with chdir(project):
        for source in sources:
            generated = create_file_mutants(source)
            if generated.error is not None:
                raise generated.error
            for key in raw_exits(Path("mutants") / source.with_suffix(".py.meta")):
                if (owner := mutant_owner(key)) in costs:
                    weights[key] = costs[owner]
    return balanced_keys(weights, count)


def run_domain(
    root: Path,
    head: str,
    package: Path,
    domain: Domain,
    coverage: Path,
    files: list[FileScope],
    evidence: Path,
    *,
    shard: int = 1,
    shards: int = 1,
) -> bool:
    routes, durations = engine_inputs(root, package, domain, coverage, files)
    if not durations:
        return False
    sources = [package_source(record["file"], package) for record in files]
    with TemporaryDirectory(prefix="mutmut-gate-") as temporary:
        project = Path(temporary).resolve()
        repo = project / "repo"
        git(root, "clone", "--quiet", "--shared", "--no-checkout", str(root), str(repo))
        git(repo, "checkout", "--quiet", "--detach", head)
        (project / "pyproject.toml").write_text(
            engine_config(domain, [path.as_posix() for path in sources], sorted(durations))
        )
        with chdir(project):
            write_stats(routes, durations)
        furnish_source(project, repo, package)
        write_json(
            evidence / "clean-routes.json", {key: sorted(nodes) for key, nodes in routes.items()}
        )
        run_selection(project, domain, sources, routes, durations, evidence, shard, shards)
        for record, source in zip(files, sources, strict=True):
            result = evidence / "raw" / (record["file"] + ".meta")
            result.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(project / "mutants" / source.with_suffix(".py.meta"), result)
    return True


def run_selection(
    project: Path,
    domain: Domain,
    sources: list[Path],
    routes: dict[str, set[str]],
    durations: dict[str, float],
    evidence: Path,
    shard: int,
    shards: int,
) -> None:
    if shards == 1:
        patterns = [escape(owner) + "__mutmut_*" for owner in routes]
    else:
        patterns = shard_keys(project, sources, routes, durations, shards)[shard - 1]
    if patterns:
        execute_engine(project, domain, evidence, patterns)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--package", choices=PACKAGES, required=True)
    parser.add_argument("--domain", choices=SHARDS, required=True)
    parser.add_argument("--shard", type=int, required=True)
    parser.add_argument("--coverage", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    indices = shard_indices(args.package, args.domain)
    if args.shard not in indices:
        parser.error(f"Shard must be between 1 and {len(indices)} for this package and domain")
    root = Path.cwd()
    scope = function_scope(root, args.base, args.head)
    tree = identity(root)
    if scope["head"] != tree["sha"]:
        parser.error("The checkout must match the requested mutation head")
    package = PACKAGES[args.package]
    files = files_in_package(scope["files"], package)
    args.output.mkdir(parents=True)
    executed = bool(files) and run_domain(
        root,
        scope["head"],
        package,
        args.domain,
        args.coverage.resolve(),
        files,
        args.output.resolve(),
        shard=args.shard,
        shards=len(indices),
    )
    write_json(
        args.output / "manifest.json",
        {
            **tree,
            "base": scope["base"],
            "version": MUTMUT_VERSION,
            "package": args.package,
            "domain": args.domain,
            "shard": args.shard,
            "executed": executed,
        },
    )


if __name__ == "__main__":
    main()
