"""An offline install must use the wheel pair and flavour it claims to verify."""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from scripts.offline_wheelhouse import (
    _stage_mcp,
    _stage_terminology,
    export_runtime_locks,
    verify_staged,
)
from scripts.rehearse_wheelhouse import PACKAGED_RECORD, read_mcp_wheel, verify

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
    def stage_candidate(self, root: Path) -> Path:
        provided = root / "provided"
        provided.mkdir()
        assemble_fixture(provided, with_index=True)
        (wheel,) = provided.glob("nci_sip_mcp-*.whl")
        record = Path("nci_sip_mcp/terminology-index.toml")
        source = root / "src" / record
        source.parent.mkdir(parents=True)
        with ZipFile(wheel) as archive:
            source.write_bytes(archive.read(record.as_posix()))
        staging = root / "staging"
        staging.mkdir()
        _stage_mcp(root, staging, Path(sys.executable), provided)
        _stage_terminology(root, staging, provided)
        return staging

    def test_staged_inputs_refuse_a_different_wheel_lock(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            staging = self.stage_candidate(root)
            lock = staging / "terminology-index.txt"
            lock.write_text(lock.read_text().replace("--hash=sha256:", "--hash=sha256:0"))
            with self.assertRaisesRegex(ValueError, "Staged terminology install lock differs"):
                verify_staged(root, staging)

    def test_staged_inputs_refuse_different_wheel_bytes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            staging = self.stage_candidate(root)
            (wheel,) = staging.glob("terminology_semantic_index-*.whl")
            wheel.write_bytes(wheel.read_bytes() + b"not the pinned wheel")
            with self.assertRaisesRegex(ValueError, "Staged terminology wheel differs"):
                verify_staged(root, staging)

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

    def test_rehearsal_refuses_a_receipt_with_the_wrong_mcp_digest(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipt = assemble_fixture(root, with_index=True)
            receipt["mcp_sha256"] = "f" * 64
            (root / "delivery.json").write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "Wheelhouse MCP receipt"):
                verify(root, "base")

    def test_mcp_wheel_pin_must_be_complete_and_unambiguous(self):
        commit = terminology_pin.read_commit()
        record = terminology_pin.MANIFEST.read_text()
        with TemporaryDirectory() as directory:
            output = Path(directory)
            for content, diagnostic in (
                (
                    record.replace("wheel_sha256 =", "wrong_field ="),
                    "Invalid MCP wheel terminology pin",
                ),
                (record.replace(commit, commit[:8]), "needs a full Git commit"),
            ):
                with self.subTest(diagnostic=diagnostic):
                    wheel = write_wheel(output, "nci-sip-mcp", "0.99.0", {PACKAGED_RECORD: content})
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        read_mcp_wheel(wheel)
            with ZipFile(wheel, "a") as archive, self.assertWarns(UserWarning):
                archive.writestr(PACKAGED_RECORD, record)
            with self.assertRaisesRegex(ValueError, "Duplicate terminology pin"):
                read_mcp_wheel(wheel)

    def test_refuses_a_wheel_for_a_different_distribution(self):
        with TemporaryDirectory() as directory:
            wheel = write_wheel(Path(directory), "wrong-package", "0.99.0", {})
            with self.assertRaisesRegex(ValueError, "Invalid MCP wheel"):
                read_mcp_wheel(wheel)

    def test_refuses_a_nonregistry_dependency_in_the_runtime_export(self):
        def export(argv, _root):
            Path(argv[-1]).write_text("-e ./acceptance\n")

        with (
            TemporaryDirectory() as directory,
            patch("scripts.offline_wheelhouse._run", side_effect=export),
            self.assertRaisesRegex(
                ValueError, "server wheelhouse requires registry-only runtime pins"
            ),
        ):
            export_runtime_locks(ROOT, Path(directory))

    def test_legacy_wheel_matches_a_source_without_a_terminology_record(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            provided = root / "provided"
            provided.mkdir()
            assemble_fixture(provided, with_index=False)
            staging = root / "staging"
            staging.mkdir()
            mcp = _stage_mcp(root, staging, Path(sys.executable), provided)
            self.assertEqual(mcp.version, "0.58.0")
            self.assertIsNone(mcp.pin)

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
            probe = (
                "from pathlib import Path; import sys; "
                "from scripts.rehearse_wheelhouse import verify; "
                "verify(Path(sys.argv[1]), 'indexed')"
            )
            result = subprocess.run(  # noqa: S603 - real rehearsal in an isolated child
                [sys.executable, "-c", probe, str(root)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("Wheelhouse flavour membership: missing ['mcp', 'numpy']", result.stderr)
