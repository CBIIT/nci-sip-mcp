"""The local portal finds its stylesheets and footer data whatever the working directory, and
refuses to start without a valid footer table."""

import os
import select
import shutil
import subprocess
import sys
import time
import tomllib
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.processes import stop

ROOT = Path(__file__).resolve().parents[1]
# Keep the prior per-path wait budget after switching from retrying to one request.
PORTAL_WAIT_SECONDS = 15
FOOTER = """[project.extra.footer]
contact_url = "https://example.test/contact"
agencies = [{ label = "Agency", url = "https://example.test/agency" }]
policies = [{ label = "Policy", url = "https://example.test/policy" }]
"""

BROKEN_FOOTERS = {
    "no footer table": "[project]\nsite_name = 'x'\n",
    "not toml": "[project.extra.footer\n",
    "no contact": FOOTER.replace("contact_url", "contact"),
    "empty agencies": FOOTER.replace(
        '[{ label = "Agency", url = "https://example.test/agency" }]', "[]"
    ),
    "link not a table": FOOTER.replace(
        '[{ label = "Agency", url = "https://example.test/agency" }]', '["x"]'
    ),
    "link without url": FOOTER.replace(', url = "https://example.test/policy"', ""),
    "link url not https": FOOTER.replace("https://example.test/policy", "javascript:alert(1)"),
    "link url plain http": FOOTER.replace(
        "https://example.test/policy", "http://example.test/policy"
    ),
    "link without label": FOOTER.replace('label = "Agency", ', ""),
}


def _get(port: int, path: str) -> tuple[int, str, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}{path}", timeout=PORTAL_WAIT_SECONDS) as response:
        return response.status, response.headers["Content-Type"], response.read().decode()


def _portal(root: Path, directory: str | Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "scripts.portal", "serve", "--port", "0"],
        cwd=directory,
        env={**os.environ, "PYTHONPATH": str(root)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


class PortalLaunchTest(unittest.TestCase):
    def _bound_port(self, server: subprocess.Popen[bytes]) -> int:
        if server.stdout is None:
            self.fail("Portal child had no stdout pipe")
        self.assertTrue(
            select.select([server.stdout], [], [], PORTAL_WAIT_SECONDS)[0],
            "Portal did not report its endpoint",
        )
        announced = server.stdout.readline().decode().strip()
        self.assertRegex(announced, r"\ALocal validation: http://127\.0\.0\.1:[1-9][0-9]*/\Z")
        port = int(announced.rsplit(":", 1)[1].removesuffix("/"))
        self.assertLessEqual(port, 65535)
        return port

    def test_styled_page_with_footer_is_served_when_started_from_another_directory(self):
        project = tomllib.loads((ROOT / "docs/site-assets/zensical.toml").read_text())["project"]
        with TemporaryDirectory() as directory, _portal(ROOT, directory) as server:
            try:
                port = self._bound_port(server)
                page = _get(port, "/")
                styles = [_get(port, f"/assets/{n}.css") for n in ("ncids", "portal")]
            finally:
                stop(server)
        self.assertIn("footer", project.get("extra", {}))
        contact = project["extra"]["footer"]["contact_url"]
        self.assertIn(f'href="{contact}"', page[2])
        self.assertEqual(
            [(status, mime) for status, mime, _ in styles],
            [(200, "text/css; charset=utf-8")] * 2,
        )


class FooterStartupTest(unittest.TestCase):
    """A copy of the code and assets with a broken configuration, started as `pdm run portal`."""

    def copy_with(self, directory, text):
        root = Path(directory)
        shutil.copytree(
            ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__")
        )
        assets = root / "docs/site-assets"
        shutil.copytree(ROOT / "docs/site-assets/fonts", assets / "fonts")
        for name in ("ncids.css", "portal.css"):
            shutil.copyfile(ROOT / "docs/site-assets" / name, assets / name)
        (assets / "zensical.toml").write_text(text)
        return root

    def test_a_missing_or_malformed_footer_table_stops_startup_naming_the_file(self):
        with TemporaryDirectory() as directory:
            servers = {}
            for name, text in BROKEN_FOOTERS.items():
                root = self.copy_with(Path(directory) / name.replace(" ", "-"), text)
                servers[name] = _portal(root, root)
            deadline = time.monotonic() + 20
            outcomes = {}
            for name, server in servers.items():
                try:
                    _, stderr = server.communicate(timeout=max(0.1, deadline - time.monotonic()))
                    outcomes[name] = (server.returncode != 0, b"zensical.toml" in stderr)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.communicate()
                    outcomes[name] = ("still serving", "")
        self.assertEqual(outcomes, dict.fromkeys(BROKEN_FOOTERS, (True, True)))
