"""Verify an offline installation set without a checkout or network."""

import argparse
import hashlib
import json
import re
import subprocess
import venv
from dataclasses import dataclass
from email.message import Message
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

FLAVORS = {"base": (), "server": ("mcp",), "indexed": ("mcp", "numpy")}
INDEX_REQUIREMENT = re.compile(r"terminology-semantic-index==[0-9][0-9A-Za-z.]*")


@dataclass(frozen=True, slots=True)
class McpWheel:
    version: str
    sha256: str


def sha256_file(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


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


def read_mcp_wheel(wheel: Path) -> McpWheel:
    info = wheel.name.removesuffix("-py3-none-any.whl") + ".dist-info"
    with ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(f"{info}/METADATA"))
    version = metadata["Version"]
    if metadata["Name"] != "nci-sip-mcp" or not version:
        raise ValueError("Invalid MCP wheel for offline installation")
    requirements = _base_requirements(metadata)
    if len(requirements) != 1 or INDEX_REQUIREMENT.fullmatch(requirements[0]) is None:
        raise ValueError("The MCP wheel must require exactly one terminology index version")
    return McpWheel(version, sha256_file(wheel))


INSTALLED = """
from importlib.metadata import distribution, distributions, version
import json
import sys
expected = json.loads(sys.argv[1])
flavor_packages = set(json.loads(sys.argv[2]))
direct = json.loads(distribution('nci-sip-mcp').read_text('direct_url.json'))
assert version('nci-sip-mcp') == expected['mcp_version'], 'Incorrect installed MCP version'
mcp_digest = direct['archive_info']['hashes']['sha256']
assert mcp_digest == expected['mcp_sha256'], 'Incorrect installed MCP wheel digest'
names = {item.metadata['Name'] for item in distributions()}
installed_flavor = names & {'mcp', 'numpy'}
missing = sorted(flavor_packages - installed_flavor)
unexpected = sorted(installed_flavor - flavor_packages)
assert not missing and not unexpected, (
    f'Wheelhouse flavour membership: missing {missing}; unexpected {unexpected}'
)
"""


def _delivery_identity(wheelhouse: Path) -> str:
    identity = (wheelhouse / "delivery.json").read_text()
    expected = json.loads(identity)
    (wheel,) = wheelhouse.glob("nci_sip_mcp-*.whl")
    mcp = read_mcp_wheel(wheel)
    if expected["mcp_version"] != mcp.version or expected["mcp_sha256"] != mcp.sha256:
        raise ValueError("Wheelhouse MCP receipt differs from the staged wheel")
    return identity


def verify(wheelhouse: Path, flavor: str) -> None:
    identity = _delivery_identity(wheelhouse)
    flavor_packages = json.dumps(FLAVORS[flavor])
    with TemporaryDirectory(prefix="installed-wheelhouse-") as temporary:
        scratch = Path(temporary)
        environment = scratch / "venv"
        venv.EnvBuilder(with_pip=True).create(environment)
        python = str(environment / "bin/python")
        install = [python, "-I", "-m", "pip", "--isolated", "install", "--no-index"]
        subprocess.run(  # noqa: S603 - explicit local lock and owned environment
            [
                *install,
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
        subprocess.run(  # noqa: S603 - hash-locked local wheel file only
            [*install, "--no-deps", "--require-hashes", "-r", "mcp.txt"],
            cwd=wheelhouse,
            check=True,
        )
        # `pip check` proves that the installed index is the version the MCP wheel requires.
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
    parser.add_argument("wheelhouse", type=Path)
    args = parser.parse_args()
    for flavor in FLAVORS:
        verify(args.wheelhouse.resolve(), flavor)


if __name__ == "__main__":
    main()
