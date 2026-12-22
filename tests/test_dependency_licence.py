"""The licence reporter can resolve only the reviewed root Git requirement."""

import io
import json
import os
import shutil
import subprocess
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
        self.pin = self.root / "src/nci_sip_mcp/terminology-index.toml"
        self.pin.parent.mkdir(parents=True)
        self.pin.write_bytes(terminology_pin.MANIFEST.read_bytes())
        self.project = self.root / "pyproject.toml"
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

    def review(self, graph, unknown, *, head=None, spdx="Apache-2.0", evidence_url=None):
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
                "a" * 40,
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
                "a" * 40,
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
        with (
            redirect_stdout(output),
            patch.dict(
                os.environ,
                {
                    "BASE": "a" * 40,
                    "HEAD": self.head,
                    "CHANGES": json.dumps(self.graph[1:]),
                    "INVALID": '{"unlicensed": [], "unresolved": [], "forbidden": []}',
                },
            ),
            patch.object(
                dependency_licence, "_run", side_effect=AssertionError("no resolution needed")
            ),
        ):
            self.assertEqual(dependency_licence.main(), 0)
        self.assertIn("Reviewed 6 graph changes", output.getvalue())
