"""Build and stage the verified first-party wheel from its exact Git commit."""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
import venv
from collections.abc import Sequence
from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from packaging.requirements import Requirement

from nci_sip_mcp import terminology_pin

WHEEL_REQUIREMENTS = "terminology-index.txt"


@dataclass(frozen=True, slots=True)
class WheelPin:
    commit: str
    filename: str
    sha256: str


def read_wheel_pin(root: Path) -> WheelPin:
    manifest = root / "src/nci_sip_mcp" / terminology_pin.MANIFEST.name
    commit = terminology_pin.read_commit(manifest)
    config = tomllib.loads(manifest.read_text(encoding="utf-8"))
    name = config.get("wheel")
    digest = config.get("wheel_sha256")
    if not isinstance(name, str) or not re.fullmatch(
        r"terminology_semantic_index-[\w.+]+-py3-none-any\.whl", name, re.ASCII
    ):
        raise ValueError("Invalid terminology index wheel filename")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid terminology index wheel digest")
    return WheelPin(commit, name, digest)


def _declared_extra_only(requirement: str, extras: set[str]) -> bool:
    # A platform marker is still a base requirement, even if false on the build host.
    match = re.fullmatch(r'extra == "([a-z0-9][a-z0-9-]*)"', str(Requirement(requirement).marker))
    return match is not None and match[1] in extras


def _check_metadata(wheel: Path) -> None:
    info = wheel.name.removesuffix("-py3-none-any.whl") + ".dist-info"
    with ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(f"{info}/METADATA"))
    extras = set(metadata.get_all("Provides-Extra") or ())
    if metadata["Name"] != terminology_pin.NAME or any(
        not _declared_extra_only(requirement, extras)
        for requirement in metadata.get_all("Requires-Dist") or ()
    ):
        raise ValueError("The terminology index wheel must have no base requirements")


def stage_wheel(wheel: Path, output: Path, pin: WheelPin) -> None:
    if wheel.name != pin.filename:
        raise ValueError("Unexpected terminology index wheel filename")
    with wheel.open("rb") as file:
        observed = hashlib.file_digest(file, "sha256").hexdigest()
    if observed != pin.sha256:
        raise ValueError(
            f"Terminology index {pin.commit} wheel sha256: {observed}; expected {pin.sha256}"
        )
    _check_metadata(wheel)
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(wheel, output / pin.filename)
    (output / WHEEL_REQUIREMENTS).write_text(
        f"./{pin.filename} --hash=sha256:{pin.sha256}\n", encoding="utf-8"
    )


def _run(arguments: Sequence[str], root: Path, *, env: dict[str, str] | None = None) -> str:
    return subprocess.run(  # noqa: S603 - fixed tools, reviewed source, and owned build paths
        arguments, cwd=root, env=env, stdout=subprocess.PIPE, text=True, check=True
    ).stdout.strip()


def build_python(root: Path, temporary: Path) -> Path:
    """Prepare checkout-specific build backends from its hash-locked build group."""
    requirements = temporary / "build-requirements.txt"
    _run(
        [
            "pdm",
            "export",
            "--project",
            str(root),
            "-G",
            "build",
            "--no-default",
            "-o",
            str(requirements),
        ],
        root,
    )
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


def build_wheel(root: Path, output: Path) -> WheelPin:
    """Use this source tree's build lock and stage only the verified artifact."""
    pin = read_wheel_pin(root)
    with TemporaryDirectory(prefix="terminology-wheel-") as temporary:
        scratch = Path(temporary)
        python = build_python(root, scratch)
        checkout = scratch / "source"
        _run(["git", "clone", "--no-checkout", terminology_pin.REPOSITORY, str(checkout)], scratch)
        _run(["git", "checkout", "--detach", pin.commit], checkout)
        if _run(["git", "rev-parse", "HEAD"], checkout) != pin.commit:
            raise ValueError("Terminology index checkout does not match the reviewed pin")
        epoch = _run(["git", "show", "-s", "--format=%ct", "HEAD"], checkout)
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
                str(scratch),
                str(checkout),
            ],
            scratch,
            env={**os.environ, "SOURCE_DATE_EPOCH": epoch},
        )
        (wheel,) = scratch.glob("*.whl")
        backend = _run(
            [
                str(python),
                "-c",
                "from importlib.metadata import version; print(version('hatchling'))",
            ],
            scratch,
        )
        print(f"Terminology index {pin.commit}; Hatchling {backend}", file=sys.stderr)
        stage_wheel(wheel, output, pin)
        return pin


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build_wheel(args.root.resolve(), args.output.resolve())


if __name__ == "__main__":
    main()
