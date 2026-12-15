"""Public documentation is assembled from reviewed sources, never a results directory."""

import json
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.docs_site import build_identity, navigation_pages, stage_pages

PUBLIC_NAVIGATION = [
    {
        "Start here": [
            {"Overview": "README.md"},
            {"Functional status": "docs/functional-status.md"},
            {"Run locally": "docs/local-guide.md"},
            {"Installer target interface": "docs/installer-targets.md"},
            {"Quickstart": "QUICKSTART.md"},
            {"Request identification": "docs/request-identification.md"},
            {"Domain users and UAT": "docs/user-acceptance.md"},
            {"Behavioral stories": "docs/behavioural-tests.md"},
        ]
    },
    {
        "Architecture and deployment": [
            {"Architecture": "ARCHITECTURE.md"},
            {"NCIt semantic index": "docs/ncit-semantic-index.md"},
            {"EVS index migration": "docs/index-migration.md"},
            {"Content-injection threat model": "docs/threat-model.md"},
            {"Local and cloud deployment": "docs/deployment.md"},
            {"Operations and authorization evidence": "docs/operations.md"},
            {"HTTP transport": "docs/transport.md"},
            {"Container operations": "docs/container.md"},
            {"Local companion containers": "docs/companion-containers.md"},
            {"Caller permissions": "docs/caller-permissions.md"},
            {"Governed HTTP boundary": "docs/governed-http.md"},
            {"SI architecture decision": "docs/decisions/001-si-architecture-alignment.md"},
        ]
    },
    {
        "Contracts and evaluation": [
            {"Behavior specification": "docs/specification.md"},
            {"Acceptance suite": "acceptance/README.md"},
            {"Benchmark definitions": "docs/benchmark.md"},
            {"Retrieval evaluation": "docs/retrieval-evaluation.md"},
            {"Evaluation dataset": "docs/evaluation/ncit-v1-notes.md"},
            {"Assisted task evaluation": "docs/assisted-evaluation.md"},
            {"Run evidence contract": "docs/evidence-contract.md"},
            {"Local validation dashboard": "docs/local-validation.md"},
        ]
    },
    {
        "Contributing and roadmap": [
            {"Contributing": "CONTRIBUTING.md"},
            {"Documentation website": "docs/documentation-site.md"},
            {"Government website assurance": "docs/government-site-assurance.md"},
            {"Implementation plan": "docs/implementation-plan.md"},
            {"Portal plan": "docs/portal-plan.md"},
            {"Deferred capabilities": "docs/deferred-capabilities.md"},
            {"Gateway assessment": "docs/wxmcp-assessment.md"},
            {"Upstream contracts": "docs/upstream/README.md"},
            {"Upstream team responses": "docs/upstream/team-responses-2026-10-08.md"},
            {"EVS": "docs/upstream/evs.md"},
            {"caDSR": "docs/upstream/cadsr.md"},
            {"CDE AI Engine evaluation": "docs/upstream/cadsr-ai-engine.md"},
            {"Shared SI": "docs/upstream/ssis.md"},
            {"Shared SI query dependencies": "docs/upstream/ssis-dependencies.md"},
        ]
    },
]


class SiteStagingTest(unittest.TestCase):
    def test_public_navigation_publishes_the_complete_reviewed_reader_paths(self):
        root = Path(__file__).resolve().parents[1]
        config = tomllib.loads((root / "docs/site-assets/zensical.toml").read_text())
        self.assertEqual(config["project"]["nav"], PUBLIC_NAVIGATION)
        pages = navigation_pages(config["project"]["nav"])
        self.assertEqual(len(pages), len(set(pages)))
        stage_pages(root, self.destination, pages)
        expected_pages = {
            path
            for group in PUBLIC_NAVIGATION
            for section in group.values()
            for entry in section
            for path in entry.values()
        }
        self.assertEqual(
            {str(path.relative_to(self.destination)) for path in self.destination.rglob("*.md")},
            expected_pages,
        )
        self.assertFalse((self.destination / "docs/evidence").exists())
        for name in (
            "docs/local-guide.md",
            "docs/installer-targets.md",
            "docs/ncit-semantic-index.md",
            "docs/index-migration.md",
            "docs/user-acceptance.md",
        ):
            with self.subTest(page=name):
                self.assertEqual((self.destination / name).read_bytes(), (root / name).read_bytes())

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "docs").mkdir()
        (self.root / "README.md").write_text("# Public overview\n")
        (self.root / "docs/guide.md").write_text("# Domain guide\n")
        (self.root / "docs/result.json").write_text("PRIVATE-RESULT-CANARY")
        (self.root / "docs/extra.md").write_text("UNREVIEWED-CANARY")
        self.pages = ["README.md", "docs/guide.md"]
        self.destination = self.root / "stage"

    def test_only_reviewed_pages_enter_fresh_staging(self):
        stage_pages(self.root, self.destination, self.pages)
        self.assertEqual((self.destination / "README.md").read_text(), "# Public overview\n")
        self.assertEqual((self.destination / "docs/guide.md").read_text(), "# Domain guide\n")
        self.assertFalse((self.destination / "docs/result.json").exists())
        self.assertFalse((self.destination / "docs/extra.md").exists())

    def test_existing_output_is_not_reused_or_recursively_deleted(self):
        self.destination.mkdir()
        sentinel = self.destination / "human.txt"
        sentinel.write_text("KEEP")
        with self.assertRaises(FileExistsError):
            stage_pages(self.root, self.destination, self.pages)
        self.assertEqual(sentinel.read_text(), "KEEP")

    def test_symlinked_page_and_parent_directory_are_rejected(self):
        (self.root / "linked.md").symlink_to(self.root / "README.md")
        (self.root / "alias").symlink_to(self.root / "docs", target_is_directory=True)
        for name in ("linked.md", "alias/guide.md"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                stage_pages(self.root, self.destination, [name])
            self.assertFalse(self.destination.exists())

    def test_absolute_escape_and_non_document_paths_are_rejected_before_writes(self):
        for name in ("../outside.md", str(self.root / "README.md"), "docs/result.json"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                stage_pages(self.root, self.destination, [name])
            self.assertFalse(self.destination.exists())

    def test_duplicate_or_missing_pages_do_not_leave_partial_staging(self):
        for pages in (["README.md", "README.md"], ["README.md", "missing.md"], []):
            with self.subTest(pages=pages), self.assertRaises((ValueError, FileNotFoundError)):
                stage_pages(self.root, self.destination, pages)
            self.assertFalse(self.destination.exists())

    def test_development_identity_does_not_relabel_installed_version_as_a_release(self):
        identity = build_identity("a" * 40, "0.16.0", dirty=True)
        self.assertEqual(identity["channel"], "development")
        self.assertEqual(identity["package_version"], "0.16.0")
        self.assertIsNone(identity["release_tag"])
        self.assertTrue(identity["dirty"])

    def test_invalid_build_identity_reports_exact_refusals(self):
        source = "a" * 40
        defaults = {"source_commit": source, "package_version": "0.16.0", "dirty": False}
        tagged = {"release_tag": "v0.17.0"}
        unverified = "Release documentation requires clean source at the verified tag"
        for case, overrides, reason in (
            (
                "malformed source commit",
                {"source_commit": "<script>"},
                "Documentation needs its full source commit",
            ),
            (
                "malformed installed version",
                {"package_version": "<script>"},
                "Invalid installed package version",
            ),
            (
                "non-Boolean dirty state",
                {"dirty": 1},
                "Dirty source state must be explicitly recorded",
            ),
            ("commit without a tag", {"tag_commit": source}, "A tag commit requires a release tag"),
            ("malformed release tag", {"release_tag": "latest"}, "Invalid release tag"),
            ("dirty release", tagged | {"dirty": True, "tag_commit": source}, unverified),
            ("mismatched tag commit", tagged | {"tag_commit": "b" * 40}, unverified),
            ("missing tag commit", tagged, unverified),
        ):
            with self.subTest(case=case):
                with self.assertRaises(ValueError) as raised:
                    build_identity(**(defaults | overrides))
                self.assertEqual(str(raised.exception), reason)

    def test_verified_tag_is_separate_from_installed_package_version(self):
        identity = build_identity(
            "a" * 40, "0.16.0", dirty=False, release_tag="v0.17.0", tag_commit="a" * 40
        )
        self.assertEqual(identity["channel"], "release")
        self.assertEqual(identity["release_tag"], "v0.17.0")
        self.assertEqual(identity["package_version"], "0.16.0")
        self.assertEqual(json.loads(json.dumps(identity)), identity)

    def test_oversized_or_invalid_utf8_page_is_rejected_before_staging(self):
        with patch("scripts.docs_site.MAX_PAGE_BYTES", 8), self.assertRaises(ValueError):
            stage_pages(self.root, self.destination, self.pages)
        (self.root / "README.md").write_bytes(b"\xff")
        with self.assertRaises(UnicodeDecodeError):
            stage_pages(self.root, self.destination, self.pages)
        self.assertFalse(self.destination.exists())
