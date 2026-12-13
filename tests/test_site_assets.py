"""Local typography keeps its reviewed upstream bytes and licence provenance; the shared NCIDS
stylesheet is separate from the site overrides and loads before them."""

import hashlib
import json
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import site_assets
from scripts.site_assets import FONT_FILES


class SiteAssetsTest(unittest.TestCase):
    def test_footer_requires_policy_links_and_names_the_configuration_file(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "zensical.toml"
            source.write_text(
                '[project.extra.footer]\ncontact_url = "https://example.test/contact"\n'
                'agencies = [{ label = "Agency", url = "https://example.test/agency" }]\n'
                "policies = []\n",
                encoding="utf-8",
            )
            with (
                patch.object(site_assets, "FOOTER_SOURCE", source),
                self.assertRaises(ValueError) as raised,
            ):
                site_assets.load_footer()
            self.assertEqual(
                str(raised.exception),
                f"{source}: [project.extra.footer] needs a non-empty list policies",
            )

    def test_footer_refuses_a_non_https_url_and_names_the_configuration_file(self):
        contact = "https://example.test/contact"
        config = (
            "[project.extra.footer]\n"
            f'contact_url = "{contact}"\n'
            'agencies = [{ label = "Agency", url = "https://example.test/agency" }]\n'
            'policies = [{ label = "Policy", url = "https://example.test/policy" }]\n'
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "zensical.toml"
            with patch.object(site_assets, "FOOTER_SOURCE", source):
                source.write_text(config, encoding="utf-8")
                self.assertEqual(site_assets.load_footer().contact_url, contact)

                source.write_text(
                    config.replace(contact, "http://example.test/contact"), encoding="utf-8"
                )
                with self.assertRaises(ValueError) as raised:
                    site_assets.load_footer()
                self.assertEqual(
                    str(raised.exception), f"{source}: footer URLs must be https:// strings"
                )

    def test_footer_distinguishes_invalid_toml_from_missing_footer_fields(self):
        cases = (
            ("syntax", "!\n", "not valid TOML (Invalid statement (at line 1, column 1))"),
            ("table", "[project.extra]\n", "the [project.extra.footer] table is missing"),
            (
                "policy label",
                (
                    '[project.extra.footer]\ncontact_url = "https://example.test/contact"\n'
                    'agencies = [{ label = "Agency", url = "https://example.test/agency" }]\n'
                    'policies = [{ url = "https://example.test/policy" }]\n'
                ),
                "every footer link in policies needs a label",
            ),
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "zensical.toml"
            with patch.object(site_assets, "FOOTER_SOURCE", source):
                for case, config, diagnostic in cases:
                    with self.subTest(case=case):
                        source.write_text(config, encoding="utf-8")
                        with self.assertRaises(ValueError) as raised:
                            site_assets.load_footer()
                        self.assertEqual(str(raised.exception), f"{source}: {diagnostic}")

    def test_every_shipped_font_and_licence_matches_its_pinned_source_digest(self):
        root = Path("docs/site-assets/fonts")
        sources = json.loads((root / "sources.json").read_text())
        self.assertEqual(set(sources), set(FONT_FILES) - {"sources.json"})
        for name, source in sources.items():
            with self.subTest(name=name):
                self.assertRegex(
                    source["url"],
                    r"^https://raw\.githubusercontent\.com/google/fonts/[a-f0-9]{40}/",
                )
                self.assertEqual(
                    hashlib.sha256((root / name).read_bytes()).hexdigest(), source["sha256"]
                )


class StylesheetTest(unittest.TestCase):
    def test_shared_ncids_rules_are_separate_from_the_material_overrides(self):
        root = Path("docs/site-assets")
        shared = (root / "ncids.css").read_text()
        overrides = (root / "site.css").read_text()
        for rule in ("@font-face", ".nci-footer__inner"):
            self.assertIn(rule, shared)
            self.assertNotIn(rule, overrides)

    def test_documentation_loads_the_shared_rules_before_the_overrides(self):
        config = tomllib.loads(Path("docs/site-assets/zensical.toml").read_text())
        self.assertEqual(config["project"]["extra_css"], ["assets/ncids.css", "assets/site.css"])
