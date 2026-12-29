"""An offline install must use the wheel pair and flavour it claims to verify."""

import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from scripts import offline_wheelhouse
from scripts.offline_wheelhouse import export_runtime_locks
from scripts.rehearse_wheelhouse import read_mcp_wheel, verify

ROOT = Path(__file__).resolve().parents[1]
INDEX = "terminology-semantic-index"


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


def assemble_fixture(output: Path, *, requirement: str = f"{INDEX}==1.0.0") -> dict:
    index = write_wheel(output, INDEX, "1.0.0", {"terminology_semantic_index/__init__.py": ""})
    for flavor in ("base", "server", "indexed"):
        (output / f"{flavor}.txt").write_text(
            f"{INDEX}==1.0.0 --hash=sha256:{wheel_digest(index)}\n"
        )
    files = {"nci_sip_mcp/cli.py": 'print("installed CLI fixture")\n'}
    mcp = write_wheel(output, "nci-sip-mcp", "0.99.0", files, f"Requires-Dist: {requirement}\n")
    (output / "mcp.txt").write_text(wheel_requirement(mcp))
    receipt = {
        "mcp_commit": "a" * 40,
        "mcp_version": "0.99.0",
        "mcp_sha256": wheel_digest(mcp),
    }
    (output / "delivery.json").write_text(json.dumps(receipt))
    return receipt


class WheelhouseBindingTest(unittest.TestCase):
    def test_candidate_receipt_binds_the_clean_checkout(self):
        with TemporaryDirectory() as directory:
            scratch = Path(directory)
            root, output = scratch / "source", scratch / "out"
            package = root / "src/nci_sip_mcp"
            package.mkdir(parents=True)
            (package / "__init__.py").touch()
            (package / "cli.py").write_text('print("selected checkout")\n')
            (root / "pyproject.toml").write_text(
                '[build-system]\nrequires = ["pdm-backend"]\nbuild-backend = "pdm.backend"\n'
                '[project]\nname = "nci-sip-mcp"\nversion = "0.99.0"\nrequires-python = ">=3.14"\n'
                f'dependencies = ["{INDEX}==1.0.0"]\n'
            )
            commit = self.commit_source(root)
            run = offline_wheelhouse._run

            def without_registry_download(argv, cwd):
                return "" if argv[1:4] == ["-m", "pip", "download"] else run(argv, cwd)

            with (
                patch.object(offline_wheelhouse, "_run", side_effect=without_registry_download),
                patch.object(offline_wheelhouse, "build_python", return_value=Path(sys.executable)),
                patch.object(offline_wheelhouse, "export_runtime_locks"),
            ):
                offline_wheelhouse.prepare(root, output)
                (package / "cli.py").write_text('print("uncommitted")\n')
                with self.assertRaisesRegex(ValueError, "requires a clean release or candidate"):
                    offline_wheelhouse.prepare(root, scratch / "dirty")

            receipt = json.loads((output / "delivery.json").read_text())
            (wheel,) = output.glob("nci_sip_mcp-*.whl")
            with ZipFile(wheel) as archive:
                self.assertIn(b"selected checkout", archive.read("nci_sip_mcp/cli.py"))
            self.assertEqual(
                receipt,
                {"mcp_commit": commit, "mcp_version": "0.99.0", "mcp_sha256": wheel_digest(wheel)},
            )

    @staticmethod
    def commit_source(root: Path) -> str:
        git = shutil.which("git")
        if git is None:
            raise AssertionError("Git is required for the wheelhouse source fixture")
        for args in (
            ["init", "-q", "--template="],
            ["add", "."],
            ["commit", "-qm", "fixture source"],
            ["rev-parse", "HEAD"],
        ):
            result = subprocess.run(  # noqa: S603 - fixed Git commands in the fixture tree
                [
                    git,
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=test@example.test",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            )
        return result.stdout.strip()

    def test_rehearsal_refuses_a_receipt_with_the_wrong_mcp_digest(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipt = assemble_fixture(root)
            verify(root, "base")
            receipt["mcp_sha256"] = "f" * 64
            (root / "delivery.json").write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "Wheelhouse MCP receipt"):
                verify(root, "base")

    def test_the_mcp_wheel_must_require_one_exact_index_version_and_nothing_else(self):
        for requirements in (
            "",
            f"Requires-Dist: {INDEX}>=1.0.0\n",
            f"Requires-Dist: {INDEX} @ git+https://github.com/hniedner/{INDEX}@{'a' * 40}\n",
            f"Requires-Dist: {INDEX}==1.0.0\nRequires-Dist: numpy\n",
            f"Requires-Dist: {INDEX}==1.0.0\nRequires-Dist: numpy; sys_platform == 'win32'\n",
        ):
            with self.subTest(requirements=requirements), TemporaryDirectory() as directory:
                wheel = write_wheel(Path(directory), "nci-sip-mcp", "0.99.0", {}, requirements)
                with self.assertRaisesRegex(ValueError, "exactly one terminology index version"):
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
                ValueError, "base wheelhouse requires registry-only runtime pins"
            ),
        ):
            export_runtime_locks(ROOT, Path(directory))

    def test_rehearsal_refuses_an_index_other_than_the_one_the_mcp_wheel_requires(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assemble_fixture(root, requirement=f"{INDEX}==1.0.1")
            with self.assertRaises(subprocess.CalledProcessError) as refused:
                verify(root, "base")
            self.assertEqual(refused.exception.cmd[-1], "check")

    def test_indexed_rehearsal_refuses_an_environment_without_sdk_or_numpy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assemble_fixture(root)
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
