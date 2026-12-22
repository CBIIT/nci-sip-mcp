"""Assemble an offline installation set using one MCP source tree and its locks."""

import argparse
import hashlib
import json
import shutil
import subprocess
from collections.abc import Sequence
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts.terminology_wheel import build_python, build_wheel, read_wheel_pin, stage_wheel

from nci_sip_mcp import terminology_pin


def _run(arguments: Sequence[str], root: Path) -> str:
    return subprocess.run(  # noqa: S603 - fixed tools and owned checkout/build paths
        arguments, cwd=root, stdout=subprocess.PIPE, text=True, check=True
    ).stdout.strip()


def export_runtime_locks(root: Path, output: Path) -> None:
    """Export only runtime extras; default Git and editable dev rows stay outside."""
    for flavor, groups in (
        ("server", ["-G", "server"]),
        ("indexed", ["-G", "server", "-G", "index"]),
    ):
        lock = output / f"{flavor}.txt"
        _run(
            [
                "pdm",
                "export",
                "--project",
                str(root),
                *groups,
                "--prod",
                "--no-default",
                "-o",
                str(lock),
            ],
            root,
        )
        if any(" @ " in line or line.startswith("-e ") for line in lock.read_text().splitlines()):
            raise ValueError(f"{flavor} wheelhouse requires registry-only runtime pins")


def _stage_mcp(root: Path, output: Path, python: Path, provided: Path | None) -> str:
    if provided is None:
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
    else:
        (wheel,) = provided.glob("nci_sip_mcp-*.whl")
        shutil.copyfile(wheel, output / wheel.name)
    (wheel,) = output.glob("nci_sip_mcp-*.whl")
    with wheel.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    (output / "mcp.txt").write_text(f"./{wheel.name} --hash=sha256:{digest}\n")
    with ZipFile(wheel) as archive:
        (name,) = [
            member for member in archive.namelist() if member.endswith(".dist-info/METADATA")
        ]
        metadata = BytesParser().parsebytes(archive.read(name))
    version = metadata["Version"]
    if metadata["Name"] != "nci-sip-mcp" or not version:
        raise ValueError("Invalid MCP wheel for offline installation")
    return version


def _stage_terminology(root: Path, output: Path, provided: Path | None) -> dict[str, str] | None:
    if not (root / "src/nci_sip_mcp" / terminology_pin.MANIFEST.name).is_file():
        if provided is not None:
            raise ValueError("A supplied candidate wheel set requires a terminology pin")
        return None  # The first predecessor predates the dependency.
    if provided is None:
        pin = build_wheel(root, output)
    else:
        pin = read_wheel_pin(root)
        stage_wheel(provided / pin.filename, output, pin)
    return {"commit": pin.commit, "wheel": pin.filename, "sha256": pin.sha256}


def prepare(root: Path, output: Path, provided: Path | None) -> None:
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
        version = _stage_mcp(root, staging, python, provided)
        terminology = _stage_terminology(root, staging, provided)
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
                {
                    "mcp_commit": commit,
                    "mcp_version": version,
                    "terminology": terminology,
                },
                indent=2,
            )
            + "\n"
        )
        staging.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verified-wheels", type=Path)
    args = parser.parse_args()
    prepare(args.root.resolve(), args.output.resolve(), args.verified_wheels)


if __name__ == "__main__":
    main()
