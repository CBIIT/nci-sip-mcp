"""The base distribution and PDM lock name the same immutable first-party source."""

import hashlib
import re
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from scripts.offline_wheelhouse import export_runtime_locks
from scripts.terminology_wheel import WHEEL_REQUIREMENTS, WheelPin, stage_wheel

ROOT = Path(__file__).resolve().parents[1]
NAME = "terminology-semantic-index"
ORIGIN = "https://github.com/hniedner/terminology-semantic-index"


def read_toml(path: str):
    return tomllib.loads((ROOT / path).read_text(encoding="utf-8"))


class TerminologyDeliveryTest(unittest.TestCase):
    def test_offline_runtime_exports_keep_hashes_and_exclude_checkout_dependencies(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            export_runtime_locks(ROOT, root)
            server = (root / "server.txt").read_text()
            indexed = (root / "indexed.txt").read_text()
        for lock in (server, indexed):
            self.assertRegex(lock, r"(?m)^mcp==")
            self.assertIn("--hash=sha256:", lock)
            self.assertNotIn("-e ", lock)
            self.assertNotIn("terminology-semantic-index", lock)
            self.assertNotIn("hatchling", lock)
        self.assertNotIn("numpy==", server)
        self.assertRegex(indexed, r"(?m)^numpy==")

    def test_default_lock_uses_the_packaged_git_pin(self):
        pin = read_toml("src/nci_sip_mcp/terminology-index.toml")
        self.assertEqual(pin["repository"], ORIGIN)
        self.assertRegex(pin["commit"], r"\A[0-9a-f]{40}\Z")

        (row,) = [item for item in read_toml("pdm.lock")["package"] if item["name"] == NAME]
        self.assertEqual(row["groups"], ["default"])
        self.assertEqual(row["git"], ORIGIN)
        self.assertEqual(row["ref"], pin["commit"])
        self.assertEqual(row["revision"], pin["commit"])
        self.assertFalse(row.get("dependencies"))

    def test_hatchling_is_hash_locked_for_builds_not_runtime(self):
        project = read_toml("pyproject.toml")
        build = project["dependency-groups"]["build"]
        hatchling = [requirement for requirement in build if requirement.startswith("hatchling==")]
        self.assertEqual(len(hatchling), 1, "the installer build group must pin hatchling")
        (row,) = [item for item in read_toml("pdm.lock")["package"] if item["name"] == "hatchling"]
        self.assertEqual(hatchling, [f"hatchling=={row['version']}"])
        self.assertEqual(row["groups"], ["build"])
        self.assertTrue(
            any(
                file["file"].endswith(".whl") and re.fullmatch(r"sha256:[0-9a-f]{64}", file["hash"])
                for file in row["files"]
            )
        )

    def test_matching_wheel_may_have_declared_extra_requirements_but_no_base_requirements(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            name = "terminology_semantic_index-0.1.0-py3-none-any.whl"
            wheel = root / name
            metadata = (
                "Metadata-Version: 2.4\nName: terminology-semantic-index\nVersion: 0.1.0\n"
                "Provides-Extra: index\nRequires-Dist: numpy<3,>=2.5; extra == 'index'\n"
            )
            with ZipFile(wheel, "w") as archive:
                archive.writestr("terminology_semantic_index-0.1.0.dist-info/METADATA", metadata)
            pin = WheelPin("a" * 40, name, hashlib.sha256(wheel.read_bytes()).hexdigest())
            output = root / "verified"
            stage_wheel(wheel, output, pin)
            self.assertEqual((output / name).read_bytes(), wheel.read_bytes())
            self.assertEqual(
                (output / WHEEL_REQUIREMENTS).read_text(), f"./{name} --hash=sha256:{pin.sha256}\n"
            )
            with ZipFile(wheel, "w") as archive:
                archive.writestr(
                    "terminology_semantic_index-0.1.0.dist-info/METADATA",
                    metadata + "Requires-Dist: numpy\n",
                )
            refused = root / "refused"
            with self.assertRaisesRegex(ValueError, "wheel sha256"):
                stage_wheel(wheel, refused, pin)
            for requirement in (
                "numpy",
                "numpy; sys_platform == 'win32'",
                "numpy; extra == 'other'",
            ):
                with self.subTest(requirement=requirement):
                    with ZipFile(wheel, "w") as archive:
                        archive.writestr(
                            "terminology_semantic_index-0.1.0.dist-info/METADATA",
                            metadata + f"Requires-Dist: {requirement}\n",
                        )
                    changed = WheelPin(
                        pin.commit, name, hashlib.sha256(wheel.read_bytes()).hexdigest()
                    )
                    with self.assertRaisesRegex(ValueError, "must have no base requirements"):
                        stage_wheel(wheel, refused, changed)
            self.assertFalse(refused.exists())
