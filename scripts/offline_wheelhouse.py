"""Assemble an offline installation set using one MCP source tree and its locks."""

import argparse
import json
import subprocess
import venv
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.rehearse_wheelhouse import FLAVORS, McpWheel, read_mcp_wheel

EXTRAS = {"mcp": "server", "numpy": "index"}


def _run(arguments: Sequence[str], root: Path) -> str:
    return subprocess.run(  # noqa: S603 - fixed tools and owned checkout/build paths
        arguments, cwd=root, stdout=subprocess.PIPE, text=True, check=True
    ).stdout.strip()


def _export(root: Path, output: Path, *options: str) -> None:
    _run(["pdm", "export", "--project", str(root), *options, "-o", str(output)], root)


def export_runtime_locks(root: Path, output: Path) -> None:
    """Export the base package and its runtime extras; development rows stay outside."""
    for flavor, packages in FLAVORS.items():
        lock = output / f"{flavor}.txt"
        groups = [option for package in packages for option in ("-G", EXTRAS[package])]
        _export(root, lock, "--prod", *groups)
        if any(" @ " in line or line.startswith("-e ") for line in lock.read_text().splitlines()):
            raise ValueError(f"{flavor} wheelhouse requires registry-only runtime pins")


def build_python(root: Path, temporary: Path) -> Path:
    """Prepare the checkout's build backend from its hash-locked build group."""
    requirements = temporary / "build-requirements.txt"
    _export(root, requirements, "-G", "build", "--no-default")
    environment = temporary / "venv"
    venv.EnvBuilder(with_pip=True).create(environment)
    python = environment / "bin/python"
    _run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--require-hashes",
            "--only-binary=:all:",
            "-r",
            str(requirements),
        ],
        root,
    )
    return python


def _stage_mcp(root: Path, output: Path, python: Path) -> McpWheel:
    _run(
        [
            str(python),
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-index",
            "--no-build-isolation",
            "--wheel-dir",
            str(output),
            str(root),
        ],
        root,
    )
    (wheel,) = output.glob("nci_sip_mcp-*.whl")
    mcp = read_mcp_wheel(wheel)
    (output / "mcp.txt").write_text(f"./{wheel.name} --hash=sha256:{mcp.sha256}\n")
    return mcp


def prepare(root: Path, output: Path) -> None:
    commit = _run(["git", "rev-parse", "HEAD"], root)
    if _run(["git", "status", "--porcelain"], root):
        raise ValueError("Wheelhouse requires a clean release or candidate tree")
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new wheelhouse directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="wheelhouse-", dir=output.parent) as directory:
        scratch = Path(directory)
        staging = scratch / "set"
        staging.mkdir()
        python = build_python(root, scratch)
        mcp = _stage_mcp(root, staging, python)
        export_runtime_locks(root, staging)
        _run(
            [
                str(python),
                "-m",
                "pip",
                "download",
                "--require-hashes",
                "--only-binary=:all:",
                "--dest",
                str(staging),
                "-r",
                str(staging / "indexed.txt"),
            ],
            root,
        )
        (staging / "delivery.json").write_text(
            json.dumps(
                {"mcp_commit": commit, "mcp_version": mcp.version, "mcp_sha256": mcp.sha256},
                indent=2,
            )
            + "\n"
        )
        staging.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.root.resolve(), args.output.resolve())


if __name__ == "__main__":
    main()
