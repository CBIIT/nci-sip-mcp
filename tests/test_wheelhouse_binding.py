"""An offline install must use the wheel pair and flavour it claims to verify."""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts.offline_wheelhouse import _stage_mcp
from scripts.rehearse_wheelhouse import verify

from nci_sip_mcp import terminology_pin

ROOT = Path(__file__).resolve().parents[1]


def wheel_digest(wheel: Path) -> str:
    return hashlib.sha256(wheel.read_bytes()).hexdigest()


def write_wheel(
    output: Path, name: str, version: str, files: dict[str, str], requirements: str = ""
) -> Path:
    stem = f"{name.replace('-', '_')}-{version}"
    wheel = output / f"{stem}-py3-none-any.whl"
    info = f"{stem}.dist-info"
    metadata = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n{requirements}"
    members = files | {
        f"{info}/METADATA": metadata,
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    with ZipFile(wheel, "w") as archive:
        for path, content in members.items():
            archive.writestr(path, content)
        record = f"{info}/RECORD"
        archive.writestr(record, "".join(f"{path},,\n" for path in [*members, record]))
    return wheel


def wheel_requirement(wheel: Path) -> str:
    return f"./{wheel.name} --hash=sha256:{wheel_digest(wheel)}\n"


def assemble_fixture(
    output: Path, *, with_index: bool, requirement_commit: str | None = None
) -> dict:
    version = "0.99.0" if with_index else "0.58.0"
    files = {"nci_sip_mcp/cli.py": 'print("installed CLI fixture")\n'}
    terminology = None
    requirement = ""
    if with_index:
        index = write_wheel(
            output, terminology_pin.NAME, "0.1.0", {"terminology_semantic_index/__init__.py": ""}
        )
        commit = terminology_pin.read_commit()
        terminology = {"commit": commit, "wheel": index.name, "sha256": wheel_digest(index)}
        files["nci_sip_mcp/terminology-index.toml"] = (
            f'repository = "{terminology_pin.REPOSITORY}"\ncommit = "{commit}"\n'
            f'wheel = "{index.name}"\nwheel_sha256 = "{wheel_digest(index)}"\n'
        )
        requirement = (
            "Requires-Dist: " + terminology_pin.requirement(requirement_commit or commit) + "\n"
        )
        (output / "terminology-index.txt").write_text(wheel_requirement(index))
    mcp = write_wheel(output, "nci-sip-mcp", version, files, requirement)
    (output / "mcp.txt").write_text(wheel_requirement(mcp))
    receipt = {
        "mcp_commit": "a" * 40,
        "mcp_version": version,
        "mcp_sha256": wheel_digest(mcp),
        "terminology": terminology,
    }
    (output / "delivery.json").write_text(json.dumps(receipt))
    return receipt


class WheelhouseBindingTest(unittest.TestCase):
    def test_candidate_staging_refuses_a_predecessor_mcp_wheel(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            provided = root / "provided"
            provided.mkdir()
            assemble_fixture(provided, with_index=False)
            staging = root / "staging"
            staging.mkdir()
            with self.assertRaisesRegex(ValueError, "MCP wheel terminology pin"):
                _stage_mcp(ROOT, staging, Path(sys.executable), provided)

    def test_rehearsal_refuses_a_receipt_with_the_wrong_index_commit(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipt = assemble_fixture(root, with_index=True)
            verify(root, "base")
            receipt["terminology"]["commit"] = "f" * 40
            (root / "delivery.json").write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "Wheelhouse terminology receipt"):
                verify(root, "base")

    def test_rehearsal_rejects_a_wheel_requirement_different_from_its_packaged_pin(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assemble_fixture(root, with_index=True, requirement_commit="f" * 40)
            with self.assertRaisesRegex(ValueError, "MCP wheel base requirements"):
                verify(root, "base")

    def test_indexed_rehearsal_refuses_an_environment_without_sdk_or_numpy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assemble_fixture(root, with_index=False)
            (root / "indexed.txt").write_text("")
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                verify(root, "indexed")
            self.assertEqual(raised.exception.returncode, 1)
