"""Website stories remain complete while readers browse bounded domain pages."""

import re
import unittest
from pathlib import Path

from scripts.docs_stories import partition_catalogue


class StoryPagesTest(unittest.TestCase):
    def setUp(self):
        self.source = Path("docs/behavioural-tests.md").read_text()

    def test_partition_preserves_each_case_and_routes_each_legacy_anchor(self):
        pages = partition_catalogue(self.source)
        cases = re.findall(r"<code>(.*?)</code>", self.source)
        published = re.findall(r"<code>(.*?)</code>", "".join(pages.values()))
        self.assertCountEqual(published, cases)
        overview = pages["behavioural-tests.md"]
        self.assertNotIn("<code>", overview)
        self.assertEqual(len(pages), 49)
        keys = re.findall(r'<a id="([a-z][a-z0-9-]*)"></a>', self.source)
        routes = re.findall(r'<p id="([a-z][a-z0-9-]*)"><a href="([^"]+)">', overview)
        self.assertCountEqual(routes, [(key, f"story-{key}.html") for key in keys])

    def test_story_has_context_return_links_and_collapsed_executable_evidence(self):
        pages = partition_catalogue(self.source)
        story = pages["story-concept-detail.md"]
        self.assertIn("**User goal:**", story)
        self.assertIn("**Given:**", story)
        self.assertIn("**When:**", story)
        self.assertIn("**Then:**", story)
        self.assertIn("<details>", story)
        self.assertNotIn("<details open", story)
        self.assertIn("stories-terminology.md", story)
        self.assertIn("behavioural-tests.md", story)
        self.assertIn("../acceptance/tests/test_evs", story)

    def test_invalid_catalogue_reports_exact_refusals(self):
        anchor = '<a id="concept-detail"></a>'
        sections = "Every catalogue story must have exactly one website section"
        for case, before, after, reason in (
            ("unknown story ID", anchor, '<a id="new-story"></a>', sections),
            ("duplicate story ID", anchor, f"{anchor}\n\n{anchor}", sections),
            (
                "inconsistent count",
                "Exact executable cases (8)",
                "Exact executable cases (9)",
                "Story case count disagrees with its evidence",
            ),
            (
                "missing count",
                "Exact executable cases (8)",
                "Cases unavailable",
                "Story is missing its executable case count",
            ),
            (
                "missing goal",
                "**User goal:**",
                "**Missing goal:**",
                "Story is missing its user goal",
            ),
            (
                "missing title",
                "## Discover a dependable",
                "Missing heading: Discover a dependable",
                "Story is missing its title",
            ),
            (
                "missing inventory",
                "MCP acceptance cases,",
                "Missing inventory,",
                "Catalogue is missing its inventory summary",
            ),
        ):
            with self.subTest(case=case):
                self.assertIn(before, self.source)
                with self.assertRaises(ValueError) as raised:
                    partition_catalogue(self.source.replace(before, after, 1))
                self.assertEqual(str(raised.exception), reason)
