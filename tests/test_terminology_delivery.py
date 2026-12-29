"""The index package comes from PyPI at one exact, hash-locked version on every install path."""

import re
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.offline_wheelhouse import export_runtime_locks

ROOT = Path(__file__).resolve().parents[1]
NAME = "terminology-semantic-index"


def read_toml(path: str):
    return tomllib.loads((ROOT / path).read_text(encoding="utf-8"))


class TerminologyDeliveryTest(unittest.TestCase):
    def setUp(self):
        (self.row,) = [item for item in read_toml("pdm.lock")["package"] if item["name"] == NAME]
        self.requirement = f"{NAME}=={self.row['version']}"

    def test_the_locked_package_is_an_exact_registry_release_without_requirements(self):
        self.assertEqual(read_toml("pyproject.toml")["project"]["dependencies"], [self.requirement])
        self.assertEqual(self.row["groups"], ["default"])
        self.assertFalse({"git", "url", "path"} & self.row.keys())
        # NumPy stays an extra: the base install carries nothing but this package.
        self.assertFalse(self.row.get("dependencies"))

    def test_every_install_lock_names_the_locked_wheel(self):
        (wheel,) = [file["hash"] for file in self.row["files"] if file["file"].endswith(".whl")]
        for lock in (
            "src/nci_sip_mcp/server-requirements.txt",
            "container/requirements-amd64.txt",
            "container/companion-requirements.txt",
        ):
            with self.subTest(lock=lock):
                text = (ROOT / lock).read_text()
                (entry,) = re.findall(
                    rf"^{re.escape(self.requirement)} \\\n((?:    --hash=\S+(?: \\)?\n)+)",
                    text,
                    re.M,
                )
                self.assertIn(f"--hash={wheel}", entry)

    def test_offline_runtime_exports_keep_hashes_and_exclude_checkout_dependencies(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            export_runtime_locks(ROOT, root)
            locks = {
                name: (root / f"{name}.txt").read_text() for name in ("base", "server", "indexed")
            }
        members = {"base": set(), "server": {"mcp"}, "indexed": {"mcp", "numpy"}}
        for name, lock in locks.items():
            with self.subTest(lock=name):
                pinned = set(re.findall(r"^([A-Za-z0-9_.-]+)==", lock, re.M))
                self.assertIn(NAME, pinned)
                self.assertEqual(pinned & {"mcp", "numpy", "pdm-backend", "pytest"}, members[name])
                self.assertIn("--hash=sha256:", lock)
                self.assertNotIn("-e ", lock)
