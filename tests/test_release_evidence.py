"""Malformed publication evidence cannot produce attestation identities."""

import json
import os
import subprocess
import sys
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml

import test_image_publish

ROOT = Path(__file__).resolve().parents[1]


class ImageDigestEvidenceTest(unittest.TestCase):
    def test_module_entry_rejects_bad_tag_before_any_external_command(self):
        # Let the isolated CLI write to the caller's coverage data without inheriting credentials.
        coverage_env = {
            name: os.environ[name]
            for name in ("COVERAGE_PROCESS_START", "COVERAGE_PROCESS_CONFIG", "COVERAGE_FILE")
            if name in os.environ
        }
        with TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-m", "scripts.image_publish", "--bad-tag"],
                cwd=directory,
                env=coverage_env | {"PATH": "", "PYTHONPATH": str(ROOT)},
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.splitlines()[-1:], ["ValueError: Expected a release tag"])

    def test_nonstring_digest_entries_do_not_hide_the_one_valid_image(self):
        with TemporaryDirectory() as directory, chdir(directory):
            publication = test_image_publish.ImagePublicationTest()
            publication.evidence()
            digest = "ghcr.io/new-org/project@sha256:" + "a" * 64
            with patch(
                "test_image_publish.PublicationService.run_image",
                return_value=json.dumps([None, digest]),
            ):
                publication.publish(public=True)
            self.assertIn("subject-digest=sha256:" + "a" * 64, Path("outputs").read_text())

    def test_bad_digest_cannot_write_attestation_outputs_or_upload_evidence(self):
        invalid = [
            [],
            None,
            ["ghcr.io/new-org/project@sha256:abc"],
            ["ghcr.io/other/project@sha256:" + "a" * 64],
            ["ghcr.io/new-org/project@sha256:" + "a" * 64] * 2,
            ["ghcr.io/new-org/project@sha256:" + "g" * 64],
            ["ghcr.io/new-org/project@sha256:" + "a" * 64 + "x"],
        ]
        for digests in invalid:
            with self.subTest(digests=digests), TemporaryDirectory() as directory, chdir(directory):
                publication = test_image_publish.ImagePublicationTest()
                publication.evidence()
                with (
                    patch(
                        "test_image_publish.PublicationService.run_image",
                        return_value=json.dumps(digests),
                    ),
                    self.assertRaisesRegex(ValueError, "digest"),
                ):
                    publication.publish(public=True)
                self.assertFalse(Path("outputs").exists())
                self.assertEqual(publication.service.assets, {})


class WorkflowGuardExecutionTest(unittest.TestCase):
    def execute_guard(
        self, validated: str, api_exit: int, *, ref: str = "refs/heads/main", sha: str = "a" * 40
    ):
        value = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
        script = next(s["run"] for s in value["jobs"]["release"]["steps"] if s.get("id") == "guard")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name, body in {
                "git": 'print("a" * 40)',
                "python3": "import os,sys\nfrom pathlib import Path\n"
                "assert sys.argv[1:] == ['-m', 'scripts.release_ci', 'a' * 40], sys.argv\n"
                "Path(os.environ['CI_PROBE']).touch()\n"
                "sys.exit(int(os.environ['API_EXIT']))",
            }.items():
                executable = root / name
                executable.write_text(f"#!{sys.executable}\n{body}\n")
                executable.chmod(0o755)
            output = root / "output"
            probe = root / "ci-probe"
            result = subprocess.run(  # noqa: S603 - repository script, isolated executables
                ["/bin/bash", "-c", script],
                env={
                    "PATH": directory,
                    "VALIDATED_SHA": validated,
                    "GITHUB_OUTPUT": str(output),
                    "API_EXIT": str(api_exit),
                    "GITHUB_REF": ref,
                    "GITHUB_SHA": sha,
                    "CI_PROBE": str(probe),
                },
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            return result.returncode, output.read_text() if output.exists() else "", probe.is_file()

    def test_manual_release_requires_main_ref_matching_commit_and_green_ci(self):
        self.assertEqual(
            self.execute_guard("", 0, ref="refs/heads/issue/390"),
            (1, "", False),
            "dispatch ref must be main",
        )
        self.assertEqual(
            self.execute_guard("", 0, sha="b" * 40),
            (1, "", False),
            "dispatch commit must match the checkout",
        )
        self.assertEqual(self.execute_guard("", 1), (1, "", True))
        self.assertEqual(self.execute_guard("", 0), (0, "skip=false\n", True))

    def test_automatic_release_preserves_matching_sha_and_moved_main_behavior(self):
        self.assertEqual(self.execute_guard("a" * 40, 1), (1, "", True))
        self.assertEqual(self.execute_guard("a" * 40, 0), (0, "skip=false\n", True))
        self.assertEqual(self.execute_guard("b" * 40, 1), (0, "skip=true\n", False))
