"""The cutover selects surviving function owners from the exact committed diff."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.validation.mutation_diff import git

ROOT = Path(__file__).resolve().parents[1]


class MutmutScopeTest(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.repo = Path(scratch)
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Test role")
        self.git("config", "user.email", "test@example.invalid")

    def git(self, *args):
        return git(self.repo, *args).strip()

    def write(self, name, source):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "test fixture")
        return self.git("rev-parse", "HEAD")

    def scope(self, base, head):
        result = subprocess.run(  # noqa: S603 - fixed CLI and test-owned repository
            [
                sys.executable,
                "-m",
                "scripts.validation.mutmut_scope",
                "--root",
                str(self.repo),
                "--base",
                base,
                "--head",
                head,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_selects_both_roots_and_attributes_nested_changes_to_the_outer_function(self):
        source = (
            "class Resolver:\n"
            "    @staticmethod\n"
            "    def lookup(default=1):\n"
            "        return default\n"
            "\n"
            "def decode():\n"
            "    def normalize():\n"
            "        return 'original'\n"
            "    return normalize()\n"
        )
        self.write("src/server.py", source)
        self.write("acceptance/src/reader.py", source)
        self.write("acceptance/src/limits.py", "LIMIT = 1\n")
        self.write("scripts/tool.py", source)
        base = self.commit()
        self.write("src/server.py", source.replace("default=1", "default=2"))
        self.write("acceptance/src/reader.py", source.replace("original", "changed"))
        self.write("acceptance/src/limits.py", "LIMIT = 2\n")
        self.write("scripts/tool.py", source.replace("default=1", "default=3"))
        head = self.commit()
        self.assertEqual(
            self.scope(base, head),
            {
                "base": base,
                "head": head,
                "files": [
                    {"file": "acceptance/src/limits.py", "functions": []},
                    {"file": "acceptance/src/reader.py", "functions": ["decode"]},
                    {"file": "src/server.py", "functions": ["Resolver.lookup"]},
                ],
            },
        )

    def test_deletion_selects_the_surviving_owner_and_does_not_select_its_neighbor(self):
        before = (
            "def active():\n"
            "    feature = 2\n"
            "    return 17\n"
            "\n"
            "def obsolete():\n"
            "    return 23\n"
            "\n"
            "async def neighbor():\n"
            "    return 31\n"
        )
        self.write("src/service.py", before)
        base = self.commit()
        self.write(
            "src/service.py",
            before.replace("    feature = 2\n", "").replace(
                "def obsolete():\n    return 23\n\n", ""
            ),
        )
        head = self.commit()
        self.assertEqual(
            self.scope(base, head),
            {
                "base": base,
                "head": head,
                "files": [{"file": "src/service.py", "functions": ["active"]}],
            },
        )

    def test_compares_merge_base_to_committed_head_and_has_an_explicit_empty_scope(self):
        self.write("src/main.py", "def route():\n    return 1\n")
        fork = self.commit()
        self.git("switch", "-c", "feature")
        self.write("src/main.py", "def route():\n    return 2\n")
        head = self.commit()
        self.git("switch", "main")
        self.write("src/base_only.py", "def other():\n    return 3\n")
        base = self.commit()
        self.assertEqual(
            self.scope(base, head),
            {
                "base": fork,
                "head": head,
                "files": [{"file": "src/main.py", "functions": ["route"]}],
            },
        )
        self.assertEqual(self.scope(head, head), {"base": head, "head": head, "files": []})
