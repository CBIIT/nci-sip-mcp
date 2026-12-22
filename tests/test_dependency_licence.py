"""The licence reporter can resolve only the reviewed root Git requirement."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import dependency_licence

from nci_sip_mcp import terminology_pin

GRAPH = Path(__file__).with_name("fixtures") / "advisories/first-party-licence-graph.json"


class DependencyLicenceTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.graph = json.loads(GRAPH.read_text())
        self.commit = terminology_pin.read_commit()
        self.url = f"{terminology_pin.REPOSITORY}/blob/{self.commit}/LICENSE"
        self.git("init", "-q", "--template=")
        self.project = self.root / "pyproject.toml"
        self.project.write_text("[project]\ndependencies = []\n")
        self.base = self.commit_files()
        self.pin = self.root / "src/nci_sip_mcp/terminology-index.toml"
        self.pin.parent.mkdir(parents=True)
        self.pin.write_bytes(terminology_pin.MANIFEST.read_bytes())
        self.write_requirement(terminology_pin.requirement(self.commit))
        self.head = self.commit_files()

    def git(self, *args):
        git = shutil.which("git")
        if git is None:
            self.fail("Git is required for the PR-head fixture")
        return subprocess.run(  # noqa: S603 - fixed Git operations in a private fixture repository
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
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def write_requirement(self, requirement):
        self.project.write_text(f"[project]\ndependencies = [{json.dumps(requirement)}]\n")

    def commit_files(self):
        self.git("add", ".")
        self.git("commit", "-qm", "test: fixture head")
        return self.git("rev-parse", "HEAD")

    def review(self, graph, unknown, *, base=None, head=None, spdx="Apache-2.0", evidence_url=None):
        output = io.StringIO()
        original_run = dependency_licence._run

        def run(tool, *args):
            if tool != "gh":
                return original_run(tool, *args)
            self.assertEqual(
                args,
                ("api", f"repos/hniedner/terminology-semantic-index/license?ref={self.commit}"),
            )
            return json.dumps(
                {
                    "path": "LICENSE",
                    "html_url": evidence_url or self.url,
                    "sha": "b" * 40,
                    "license": {"spdx_id": spdx},
                }
            )

        with (
            chdir(self.root),
            redirect_stdout(output),
            patch.object(dependency_licence, "_run", side_effect=run),
        ):
            dependency_licence.review(
                base or self.base,
                head or self.head,
                graph,
                {"unlicensed": unknown, "unresolved": [], "forbidden": []},
            )
        return output.getvalue()

    def test_real_graph_uses_the_committed_pin_and_logs_immutable_apache_evidence(self):
        self.write_requirement(
            "terminology-semantic-index==0.1.0"
        )  # The working tree is not evidence.
        output = self.review(self.graph, [self.graph[0]])
        self.assertIn("Reviewed 7 graph changes", output)
        self.assertIn(f"{self.commit}: Apache-2.0, {self.url}", output)

    def test_refuses_a_noncanonical_origin_or_registry_requirement_in_pr_head(self):
        for requirement in (
            terminology_pin.requirement(self.commit).replace("hniedner/", "fork/"),
            "terminology-semantic-index==0.1.0",
        ):
            with self.subTest(requirement=requirement):
                self.write_requirement(requirement)
                head = self.commit_files()
                self.write_requirement(terminology_pin.requirement(self.commit))
                with self.assertRaisesRegex(ValueError, "root runtime requirement"):
                    self.review(self.graph, [self.graph[0]], head=head)

    def test_unknown_rows_outside_the_single_root_git_addition_are_refused(self):
        row = self.graph[0]
        for change in (
            row | {"manifest": "acceptance/pyproject.toml"},
            row | {"source_repository_url": "https://github.com/fork/terminology-semantic-index"},
            row | {"version": "0.1.0", "package_url": row["package_url"] + "@0.1.0"},
        ):
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(ValueError, "every graph-reported"),
            ):
                self.review([change, *self.graph[1:]], [change])
        other = self.graph[1] | {"license": None}
        with self.assertRaisesRegex(ValueError, "every graph-reported"):
            self.review([row, other, *self.graph[2:]], [row, other])
        with self.assertRaisesRegex(ValueError, "every graph-reported"):
            self.review([*self.graph, row], [row])

    def test_does_not_recognize_the_row_without_apache_evidence(self):
        with self.assertRaisesRegex(ValueError, "No Apache-2.0 licence evidence"):
            self.review(self.graph, [self.graph[0]], spdx="NOASSERTION")

    def test_refuses_apache_evidence_for_a_different_revision(self):
        with self.assertRaisesRegex(ValueError, "exact pinned LICENSE file"):
            self.review(
                self.graph, [self.graph[0]], evidence_url=self.url.replace(self.commit, "main")
            )

    def test_refuses_a_packaged_record_from_a_different_origin(self):
        self.pin.write_text(self.pin.read_text().replace("hniedner/", "fork/"))
        with self.assertRaisesRegex(ValueError, "packaged pin does not name the canonical origin"):
            self.review(self.graph, [self.graph[0]], head=self.commit_files())

    def test_graph_silent_repin_requires_evidence_for_the_new_commit(self):
        old_commit = "c" * 40
        record = self.pin.read_text()
        self.pin.write_text(record.replace(self.commit, old_commit))
        self.write_requirement(terminology_pin.requirement(old_commit))
        old_base = self.commit_files()
        self.pin.write_text(record)
        self.write_requirement(terminology_pin.requirement(self.commit))
        head = self.commit_files()
        with self.assertRaisesRegex(ValueError, "No Apache-2.0 licence evidence"):
            self.review([], [], base=old_base, head=head, spdx="NOASSERTION")
        output = self.review([], [], base=old_base, head=head)
        self.assertIn(f"Reviewed 0 graph changes from {old_base} to {head}", output)
        self.assertIn(f"{self.commit}: Apache-2.0, {self.url}", output)

    def test_graph_silent_new_pin_logs_exact_apache_evidence(self):
        self.assertIn(f"{self.commit}: Apache-2.0, {self.url}", self.review([], []))

    def test_graph_silent_runtime_requirement_without_a_packaged_pin_is_refused(self):
        canonical = terminology_pin.requirement(self.commit)
        self.pin.unlink()
        for requirement in (
            canonical,
            canonical.replace(terminology_pin.NAME + " @", "Terminology_Semantic.Index @"),
            "terminology-semantic-index==0.1.0",
        ):
            self.write_requirement(requirement)
            head = self.commit_files()
            with (
                self.subTest(requirement=requirement),
                self.assertRaisesRegex(
                    ValueError, "root runtime requirement has no packaged Git pin"
                ),
            ):
                self.review([], [], base=self.head, head=head)

    def test_graph_silent_terminology_is_refused_outside_root_dependencies(self):
        canonical = terminology_pin.requirement(self.commit)
        record = self.pin.read_bytes()
        self.pin.unlink()
        for table, key, with_root in (
            ("project.optional-dependencies", "server", False),
            ("project.optional-dependencies", "index", False),
            ("project.optional-dependencies", "embeddings", False),
            ("dependency-groups", "test", False),
            ("dependency-groups", "build", False),
            ("dependency-groups", "release", False),
            ("tool.pdm.dev-dependencies", "acceptance", False),
            ("build-system", "requires", False),
            ("project.optional-dependencies", "server", True),
        ):
            root = [canonical] if with_root else []
            if with_root:
                self.pin.write_bytes(record)
            requirement = (
                f"-e {canonical.split(' @ ', 1)[1]}#egg={terminology_pin.NAME}"
                if table == "tool.pdm.dev-dependencies"
                else canonical
            )
            self.project.write_text(
                f"[project]\ndependencies = {json.dumps(root)}\n"
                f"[{table}]\n{key} = {json.dumps([requirement])}\n"
            )
            location = f"{table}.{key}"
            with (
                self.subTest(location=location, with_root=with_root),
                self.assertRaisesRegex(ValueError, re.escape(location)),
            ):
                self.review([], [], base=self.head, head=self.commit_files())

    def test_graph_silent_terminology_mentions_are_limited_to_two_exact_paths(self):
        root = self.project.read_text()
        ban = "tool.ruff.lint.flake8-tidy-imports.banned-api"
        self.project.write_text(
            root + f'\n[{ban}]\nterminology_semantic_index = {{ msg = "Import forbidden." }}\n'
            '[tool.future]\nnote = "terminology-semantic-index-helper is a different name."\n'
        )
        self.assertIn(
            f"{self.commit}: Apache-2.0, {self.url}", self.review([], [], head=self.commit_files())
        )

        for contents, location in (
            (
                '[tool.pdm]\nplugins = ["Terminology_Semantic.Index==0.1.0"]\n',
                "tool.pdm.plugins[0]",
            ),
            (
                '[tool.pdm.resolution.overrides]\n"Terminology_Semantic.Index" = "0.1.0"\n',
                'tool.pdm.resolution.overrides["Terminology_Semantic.Index"]',
            ),
            (
                '[[tool.future.environments]]\nnote = "Use Terminology.._-Semantic-._Index."\n',
                "tool.future.environments[0].note",
            ),
            (
                f'[{ban}]\nterminology_semantic_index = "terminology-semantic-index"\n',
                f"{ban}.terminology_semantic_index",
            ),
        ):
            self.project.write_text(root + "\n" + contents)
            with (
                self.subTest(location=location),
                self.assertRaisesRegex(ValueError, re.escape(location)),
            ):
                self.review([], [], head=self.commit_files())

    def test_merge_checkout_runs_reporter_for_a_head_that_predates_it(self):
        script = self.root / "scripts" / "dependency_licence.py"
        script.parent.mkdir()
        shutil.copyfile(Path(dependency_licence.__file__), script)
        base = self.commit_files()
        self.git("checkout", "--detach", self.base)
        (self.root / "README.md").write_text("Older PR change\n")
        head = self.commit_files()
        self.assertFalse(script.exists())
        self.git("checkout", "--detach", base)
        self.git("merge", "--no-edit", head)
        git = shutil.which("git")
        if git is None:
            self.fail("Git is required for the PR-head fixture")
        (self.root / "bin").mkdir()
        (self.root / "bin/git").symlink_to(git)
        result = subprocess.run(
            [sys.executable, "-m", "scripts.dependency_licence"],
            cwd=self.root,
            env={
                **os.environ,
                "PYTHONPATH": "",
                "PATH": str(self.root / "bin"),
                "BASE": base,
                "HEAD": head,
                "CHANGES": "[]",
                "INVALID": '{"unlicensed": [], "unresolved": [], "forbidden": []}',
            },
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.strip(), f"Reviewed 0 graph changes from {base} to {head}")

    def test_missing_github_cli_cannot_resolve_a_missing_licence(self):
        existing = shutil.which
        with (
            chdir(self.root),
            patch.object(
                dependency_licence.shutil,
                "which",
                side_effect=lambda name: None if name == "gh" else existing(name),
            ),
            self.assertRaisesRegex(ValueError, "gh is required for licence evidence"),
        ):
            dependency_licence.review(
                self.base,
                self.head,
                self.graph,
                {"unlicensed": [self.graph[0]], "unresolved": [], "forbidden": []},
            )

    def test_report_command_rejects_unverifiable_action_outputs(self):
        clean = {"unlicensed": [], "unresolved": [], "forbidden": []}
        for head, changes, invalid, diagnostic in (
            ("main", [], clean, "requires a full Git commit"),
            (self.head, ["invalid"], clean, "Expected one graph change array"),
            (self.head, [], {}, "did not establish a licence"),
            (
                self.head,
                self.graph,
                clean | {"unresolved": [self.graph[0]]},
                "forbidden or unresolved",
            ),
        ):
            with self.subTest(diagnostic=diagnostic):
                errors = io.StringIO()
                with (
                    redirect_stderr(errors),
                    patch.dict(
                        os.environ,
                        {
                            "BASE": "a" * 40,
                            "HEAD": head,
                            "CHANGES": json.dumps(changes),
                            "INVALID": json.dumps(invalid),
                        },
                    ),
                ):
                    self.assertEqual(dependency_licence.main(), 1)
                self.assertIn(diagnostic, errors.getvalue())

    def test_clean_action_report_needs_no_first_party_resolution(self):
        output = io.StringIO()
        original_run = dependency_licence._run

        def run(tool, *args):
            self.assertEqual(tool, "git", "unchanged pin does not need GitHub evidence")
            return original_run(tool, *args)

        with (
            chdir(self.root),
            redirect_stdout(output),
            patch.dict(
                os.environ,
                {
                    "BASE": self.head,
                    "HEAD": self.head,
                    "CHANGES": json.dumps(self.graph[1:]),
                    "INVALID": '{"unlicensed": [], "unresolved": [], "forbidden": []}',
                },
            ),
            patch.object(dependency_licence, "_run", side_effect=run),
        ):
            self.assertEqual(dependency_licence.main(), 0)
        self.assertIn("Reviewed 6 graph changes", output.getvalue())
