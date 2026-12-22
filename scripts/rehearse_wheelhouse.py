"""Verify candidate and predecessor sets without a checkout or network."""

import argparse
import json
import subprocess
import venv
from pathlib import Path
from tempfile import TemporaryDirectory

INSTALLED = """
from importlib.metadata import distribution, distributions, version
import json
import sys
expected = json.loads(sys.argv[1])
assert version('nci-sip-mcp') == expected['mcp_version']
names = {item.metadata['Name'] for item in distributions()}
assert ('terminology-semantic-index' in names) == (expected['terminology'] is not None), names
if expected['terminology'] is not None:
    direct = json.loads(distribution('terminology-semantic-index').read_text('direct_url.json'))
    assert direct['archive_info']['hashes']['sha256'] == expected['terminology']['sha256']
"""


def verify(wheelhouse: Path, flavor: str) -> None:
    identity = (wheelhouse / "delivery.json").read_text()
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
        subprocess.run([python, "-I", "-c", INSTALLED, identity], cwd=scratch, check=True)  # noqa: S603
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
    for flavor in ("base", "server", "indexed"):
        verify(args.candidate.resolve(), flavor)
    verify(args.predecessor.resolve(), "indexed")


if __name__ == "__main__":
    main()
