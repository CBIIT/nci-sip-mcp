"""Verify candidate and predecessor sets without a checkout or network."""

import argparse
import hashlib
import json
import re
import subprocess
import tomllib
import venv
from dataclasses import dataclass
from email.message import Message
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

PACKAGED_RECORD = "nci_sip_mcp/terminology-index.toml"
FLAVORS = {"base": (), "server": ("mcp",), "indexed": ("mcp", "numpy")}


@dataclass(frozen=True, slots=True)
class McpWheel:
    version: str
    sha256: str
    pin: dict[str, object] | None


def sha256_file(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def terminology_receipt(pin: dict[str, object] | None) -> dict[str, object] | None:
    if pin is None:
        return None
    return {"commit": pin["commit"], "wheel": pin["wheel"], "sha256": pin["wheel_sha256"]}


def _base_requirements(metadata: Message) -> list[str]:
    # PDM emits simple extra markers; a platform marker is still a base requirement.
    extras = {
        f"extra == {quote}{extra}{quote}"
        for extra in metadata.get_all("Provides-Extra") or ()
        for quote in ('"', "'")
    }
    return [
        requirement
        for requirement in metadata.get_all("Requires-Dist") or ()
        if requirement.partition(";")[2].strip() not in extras
    ]


def _validate_requirements(metadata: Message, pin: dict[str, object] | None) -> None:
    expected = []
    if pin is not None:
        expected = [f"terminology-semantic-index @ git+{pin['repository']}@{pin['commit']}"]
    if _base_requirements(metadata) != expected:
        raise ValueError("MCP wheel base requirements differ from its packaged terminology pin")


def _read_packaged_pin(archive: ZipFile) -> dict[str, object] | None:
    count = archive.namelist().count(PACKAGED_RECORD)
    if count == 0:
        return None
    if count != 1:
        raise ValueError("Duplicate terminology pin in the MCP wheel")
    pin = tomllib.loads(archive.read(PACKAGED_RECORD).decode("utf-8"))
    if set(pin) != {"repository", "commit", "wheel", "wheel_sha256"} or not all(
        isinstance(value, str) for value in pin.values()
    ):
        raise ValueError("Invalid MCP wheel terminology pin")
    if re.fullmatch(r"[0-9a-f]{40}", pin["commit"]) is None:
        raise ValueError("MCP wheel terminology pin needs a full Git commit")
    return pin


def read_mcp_wheel(wheel: Path) -> McpWheel:
    info = wheel.name.removesuffix("-py3-none-any.whl") + ".dist-info"
    with ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(f"{info}/METADATA"))
        pin = _read_packaged_pin(archive)
    version = metadata["Version"]
    if metadata["Name"] != "nci-sip-mcp" or not version:
        raise ValueError("Invalid MCP wheel for offline installation")
    _validate_requirements(metadata, pin)
    return McpWheel(version, sha256_file(wheel), pin)


INSTALLED = """
from importlib.metadata import distribution, distributions, version
import json
import sys
expected = json.loads(sys.argv[1])
flavor_packages = set(json.loads(sys.argv[2]))
def installed_sha256(name):
    direct = json.loads(distribution(name).read_text('direct_url.json'))
    return direct['archive_info']['hashes']['sha256']
assert version('nci-sip-mcp') == expected['mcp_version'], 'Incorrect installed MCP version'
mcp_digest = installed_sha256('nci-sip-mcp')
assert mcp_digest == expected['mcp_sha256'], 'Incorrect installed MCP wheel digest'
names = {item.metadata['Name'] for item in distributions()}
installed_flavor = names & {'mcp', 'numpy'}
missing = sorted(flavor_packages - installed_flavor)
unexpected = sorted(installed_flavor - flavor_packages)
assert not missing and not unexpected, (
    f'Wheelhouse flavour membership: missing {missing}; unexpected {unexpected}'
)
assert ('terminology-semantic-index' in names) == (expected['terminology'] is not None), names
if expected['terminology'] is not None:
    terminology_digest = installed_sha256('terminology-semantic-index')
    assert terminology_digest == expected['terminology']['sha256'], 'Incorrect terminology digest'
"""


def _delivery_identity(wheelhouse: Path) -> str:
    identity = (wheelhouse / "delivery.json").read_text()
    expected = json.loads(identity)
    (wheel,) = wheelhouse.glob("nci_sip_mcp-*.whl")
    mcp = read_mcp_wheel(wheel)
    if expected["mcp_version"] != mcp.version or expected["mcp_sha256"] != mcp.sha256:
        raise ValueError("Wheelhouse MCP receipt differs from the staged wheel")
    if expected["terminology"] != terminology_receipt(mcp.pin):
        raise ValueError("Wheelhouse terminology receipt differs from the MCP wheel pin")
    return identity


def verify(wheelhouse: Path, flavor: str) -> None:
    identity = _delivery_identity(wheelhouse)
    flavor_packages = json.dumps(FLAVORS[flavor])
    with TemporaryDirectory(prefix="installed-wheelhouse-") as temporary:
        scratch = Path(temporary)
        environment = scratch / "venv"
        venv.EnvBuilder(with_pip=True).create(environment)
        python = str(environment / "bin/python")
        if flavor != "base":
            subprocess.run(  # noqa: S603 - explicit local lock and owned environment
                [
                    python,
                    "-I",
                    "-m",
                    "pip",
                    "--isolated",
                    "install",
                    "--no-index",
                    "--only-binary=:all:",
                    "--require-hashes",
                    "--find-links",
                    str(wheelhouse),
                    "-r",
                    str(wheelhouse / f"{flavor}.txt"),
                ],
                cwd=scratch,
                check=True,
            )
        locks = ["-r", "mcp.txt"]
        if json.loads(identity)["terminology"] is not None:
            locks += ["-r", "terminology-index.txt"]
        subprocess.run(  # noqa: S603 - hash-locked local wheel files only
            [
                python,
                "-I",
                "-m",
                "pip",
                "--isolated",
                "install",
                "--no-index",
                "--no-deps",
                "--require-hashes",
                *locks,
            ],
            cwd=wheelhouse,
            check=True,
        )
        subprocess.run([python, "-I", "-m", "pip", "check"], cwd=scratch, check=True)  # noqa: S603
        subprocess.run(  # noqa: S603 - inspect the installed wheel metadata from a fresh environment
            [python, "-I", "-c", INSTALLED, identity, flavor_packages], cwd=scratch, check=True
        )
        subprocess.run(  # noqa: S603 - real installed CLI from outside either checkout or wheelhouse
            [python, "-I", "-m", "nci_sip_mcp.cli", "--help"],
            cwd=scratch,
            check=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("predecessor", type=Path)
    args = parser.parse_args()
    if json.loads(_delivery_identity(args.candidate))["terminology"] is None:
        raise ValueError("Candidate wheelhouse requires the terminology index pin")
    for flavor in FLAVORS:
        verify(args.candidate.resolve(), flavor)
    verify(args.predecessor.resolve(), "indexed")


if __name__ == "__main__":
    main()
