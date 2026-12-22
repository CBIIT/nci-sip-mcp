"""Assemble an offline installation set using one MCP source tree and its locks."""

import argparse
import json
import shutil
import subprocess
import tomllib
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.rehearse_wheelhouse import (
    PACKAGED_RECORD,
    McpWheel,
    read_mcp_wheel,
    sha256_file,
    terminology_receipt,
)
from scripts.terminology_wheel import (
    WHEEL_REQUIREMENTS,
    build_python,
    build_wheel,
    read_wheel_pin,
    stage_wheel,
)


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


def _check_mcp_source(root: Path, wheel: Path) -> McpWheel:
    record = root / "src" / PACKAGED_RECORD
    source = tomllib.loads(record.read_text(encoding="utf-8")) if record.is_file() else None
    mcp = read_mcp_wheel(wheel)
    if source != mcp.pin:
        raise ValueError("MCP wheel terminology pin differs from source record")
    return mcp


def verify_staged(root: Path, staging: Path) -> None:
    """Check real image and wheelhouse inputs against the source pin without network."""
    (mcp_wheel,) = staging.glob("nci_sip_mcp-*.whl")
    _check_mcp_source(root, mcp_wheel)
    pin = read_wheel_pin(root)
    (wheel,) = staging.glob("terminology_semantic_index-*.whl")
    if wheel.name != pin.filename or sha256_file(wheel) != pin.sha256:
        raise ValueError("Staged terminology wheel differs from source pin")
    expected = f"./{pin.filename} --hash=sha256:{pin.sha256}\n"
    if (staging / WHEEL_REQUIREMENTS).read_text() != expected:
        raise ValueError("Staged terminology install lock differs from source pin")
    print(f"Verified staged terminology wheel {pin.commit} sha256:{pin.sha256}")


def _stage_mcp(root: Path, output: Path, python: Path, provided: Path | None) -> McpWheel:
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
    (wheel,) = (provided if provided is not None else output).glob("nci_sip_mcp-*.whl")
    mcp = _check_mcp_source(root, wheel)
    if provided is not None:
        shutil.copyfile(wheel, output / wheel.name)
    (output / "mcp.txt").write_text(f"./{wheel.name} --hash=sha256:{mcp.sha256}\n")
    return mcp


def _stage_terminology(root: Path, output: Path, provided: Path | None) -> None:
    if provided is None:
        build_wheel(root, output)
    else:
        pin = read_wheel_pin(root)
        stage_wheel(provided / pin.filename, output, pin)
    verify_staged(root, output)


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
        mcp = _stage_mcp(root, staging, python, provided)
        if mcp.pin is not None:
            _stage_terminology(root, staging, provided)
        elif provided is not None:
            raise ValueError("A supplied candidate wheel set requires a terminology pin")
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
                    "mcp_version": mcp.version,
                    "mcp_sha256": mcp.sha256,
                    "terminology": terminology_receipt(mcp.pin),
                },
                indent=2,
            )
            + "\n"
        )
        staging.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--check-staged", type=Path)
    parser.add_argument("--verified-wheels", type=Path)
    args = parser.parse_args()
    if args.check_staged is not None:
        verify_staged(args.root.resolve(), args.check_staged.resolve())
    else:
        prepare(args.root.resolve(), args.output.resolve(), args.verified_wheels)


if __name__ == "__main__":
    main()
