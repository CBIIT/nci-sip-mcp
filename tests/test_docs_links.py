"""Published pages keep local navigation and never fetch remote badge images."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.docs_links import rewrite_page


class DocumentationLinksTest(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.site = self.root / "site"
        self.site.mkdir()
        (self.site / "guide.html").write_text('<h1 id="start">Guide</h1>')
        self.source = self.root / "repo"
        self.source.mkdir()
        (self.source / "sample.py").write_text("print('example')")

    def render(self, html):
        return rewrite_page(html, self.site / "index.html", self.site, self.source, "a" * 40)

    def test_local_links_remain_relative_for_subpath_deployment(self):
        (self.site / "nested").mkdir()
        (self.site / "nested/index.html").write_text("<h1>Nested</h1>")
        for href in ("guide.html#start", "nested/"):
            with self.subTest(href=href):
                self.assertIn(f'href="{href}"', self.render(f'<a href="{href}">Link</a>'))

    def test_repository_source_link_is_bound_to_source_commit(self):
        result = self.render('<a href="sample.py">Example</a>')
        self.assertIn(
            "https://github.com/CBIIT/nci-sip-mcp/blob/" + "a" * 40 + "/sample.py", result
        )

    def test_remote_badge_becomes_text_without_network_image_dependency(self):
        result = self.render(
            '<img src="https://example.org/badge.svg" alt="Coverage &amp; checks">'
        )
        self.assertEqual(result, "Coverage &amp; checks")

    def test_unresolved_targets_and_remote_scripts_report_exact_refusals(self):
        cases = (
            (
                "missing page",
                '<a href="missing.html">Missing</a>',
                "Unresolved documentation link: missing.html",
            ),
            (
                "missing anchor",
                '<a href="guide.html#absent">Missing heading</a>',
                "Missing documentation anchor: guide.html#absent",
            ),
            (
                "missing asset",
                '<script src="missing.js"></script>',
                "Missing local documentation asset: missing.js",
            ),
            (
                "remote script",
                '<script src="https://example.org/code.js"></script>',
                "Documentation cannot load external runtime assets or unsafe links",
            ),
        )
        for case, html, reason in cases:
            with self.subTest(case=case):
                with self.assertRaises(ValueError) as raised:
                    self.render(html)
                self.assertEqual(str(raised.exception), reason)

    def test_escaped_path_and_javascript_link_are_rejected(self):
        for href in ("../outside.html", "javascript:alert(1)", "/guide.html"):
            with self.subTest(href=href), self.assertRaises(ValueError):
                self.render(f'<a href="{href}">Link</a>')

    def test_inline_script_and_entities_survive_processing(self):
        html = "<!-- context --><script>const ok = 1 < 2;</script><p>A &amp; B &#169;</p>"
        self.assertEqual(self.render(html), html)

    def test_directory_and_excluded_document_links_resolve_without_copying_content(self):
        (self.source / "records").mkdir()
        (self.source / "decision.md").write_text("# Decision")
        result = self.render(
            '<a href="records/index.html">Records</a><a href="decision.html#decision">Decision</a>'
        )
        self.assertIn("/tree/" + "a" * 40 + "/records", result)
        self.assertIn("/blob/" + "a" * 40 + "/decision.md#decision", result)
        self.assertFalse((self.site / "decision.md").exists())
