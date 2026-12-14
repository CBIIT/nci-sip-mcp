"""The fixture companion installs only its reviewed Linux runtime, with PDM wheel hashes."""

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.companion_lock import render


def package(name, *, groups=None, marker=None, version="1.0", hashes=None):
    return {
        "name": name,
        "version": version,
        "groups": groups or ["server"],
        "marker": marker,
        "files": [
            {"file": f"{name}.whl", "hash": value} for value in (hashes or ["sha256:" + "a" * 64])
        ],
    }


class CompanionLockTest(unittest.TestCase):
    @staticmethod
    def lock_fixture(root):
        source = Path(__file__).resolve().parents[1]
        relative_lock = Path("container/companion-requirements.txt")
        (root / "scripts").mkdir()
        for name in ("companion_lock.py", "formats.py", "requirements_lock.py"):
            shutil.copyfile(source / "scripts" / name, root / "scripts" / name)
        shutil.copyfile(source / "pdm.lock", root / "pdm.lock")
        lock = root / relative_lock
        lock.parent.mkdir()
        return lock, (source / relative_lock).read_bytes()

    def test_write_replaces_stale_requirements_with_the_reviewed_lock(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lock, current = self.lock_fixture(root)
            lock.write_bytes(current + b"# stale\n")

            result = subprocess.run(
                [sys.executable, "-m", "scripts.companion_lock", "write"],
                cwd=root,
                env=os.environ | {"PYTHONPATH": str(root)},
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(lock.read_bytes(), current)

    def test_check_refuses_stale_requirements_without_rewriting_them(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lock, current = self.lock_fixture(root)
            for content, exit_code in ((current, 0), (current + b"# stale\n", 1)):
                with self.subTest(exit_code=exit_code):
                    lock.write_bytes(content)
                    result = subprocess.run(
                        [sys.executable, "-m", "scripts.companion_lock", "check"],
                        cwd=root,
                        env=os.environ | {"PYTHONPATH": str(root)},
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    if exit_code:
                        self.assertIn(
                            "Companion requirements drifted from pdm.lock; regenerate them",
                            result.stderr,
                        )
                    self.assertEqual(lock.read_bytes(), content)

    def test_runtime_groups_exclude_embedding_and_build_tools_and_other_platforms(self):
        lock = {
            "package": [
                package("mcp"),
                package("numpy", groups=["index", "embeddings"]),
                package("pytest", groups=["test"]),
                package("pyyaml", groups=["acceptance"]),
                package("torch", groups=["embeddings"]),
                package("ruff", groups=["lint"]),
                package("zensical", groups=["docs"]),
                package("pywin32", marker='sys_platform == "win32"'),
                {"name": "nci-sip-acceptance", "groups": ["acceptance"], "editable": True},
            ]
        }
        text = render(lock)
        for name in ("mcp", "numpy", "pytest", "pyyaml"):
            self.assertIn(name + "==1.0", text)
        for name in ("torch", "ruff", "zensical", "pywin32", "nci-sip-acceptance"):
            self.assertNotIn(name + "==", text)
        self.assertIn("--hash=sha256:" + "a" * 64, text)

    def test_duplicate_extra_rows_merge_wheel_hashes_without_duplicate_requirements(self):
        rows = [package("coverage"), package("coverage", hashes=["sha256:" + "b" * 64])]
        text = render({"package": rows})
        self.assertEqual(text.count("coverage==1.0"), 1)
        self.assertIn("--hash=sha256:" + "a" * 64, text)
        self.assertIn("--hash=sha256:" + "b" * 64, text)

    def test_missing_bad_hashes_and_conflicting_versions_do_not_make_an_unlocked_image(self):
        for rows in (
            [package("mcp") | {"files": []}],
            [package("mcp", hashes=["sha256:bad"])],
            [package("mcp"), package("mcp", version="2.0")],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                render({"package": rows})
