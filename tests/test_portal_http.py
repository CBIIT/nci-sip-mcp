"""Real loopback HTTP preserves the local-only boundary and serves readable result pages."""

import re
import sqlite3
import threading
import tomllib
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.portal_http import create_server
from scripts.portal_jobs import JobController
from scripts.portal_store import EvidenceStore

from test_portal_store import run_bundle


class PortalHTTPFixture(unittest.TestCase):
    def start_server(self, server):
        self.server = server
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path, *, method="GET", headers=None, raw=False):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        self.addCleanup(connection.close)
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        return response.status, dict(response.getheaders()), body if raw else body.decode()


class PortalHTTPTest(PortalHTTPFixture):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = EvidenceStore(Path(self.directory.name) / "results.sqlite")
        self.store.import_bundle(run_bundle())
        self.start_server(create_server(self.store, port=0))

    def test_every_response_carries_the_exact_content_security_policy(self):
        _, headers, _ = self.request("/")
        self.assertEqual(
            headers["Content-Security-Policy"],
            "default-src 'none'; style-src 'self'; font-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        )

    def test_local_typography_serves_exact_font_bytes_with_self_only_policy(self):
        status, headers, body = self.request("/assets/open-sans.ttf", raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(body, Path("docs/site-assets/fonts/open-sans.ttf").read_bytes())
        self.assertEqual(headers["Content-Type"], "font/ttf")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertIn("font-src 'self'", headers["Content-Security-Policy"])
        status, _, stylesheet = self.request("/assets/ncids.css")
        self.assertEqual(status, 200)
        self.assertIn('url("open-sans.ttf")', stylesheet)
        self.assertIn("font-family: Poppins", stylesheet)
        self.assertIn('font-family: "Roboto Mono"', stylesheet)

    def test_pages_link_the_two_served_stylesheets_and_carry_no_inline_style(self):
        _, _, page = self.request("/")
        self.assertEqual(
            re.findall(r'<link rel="stylesheet" href="([^"]+)">', page),
            ["/assets/ncids.css", "/assets/portal.css"],
        )
        self.assertNotIn("<style", page)
        for name in ("ncids.css", "portal.css"):
            with self.subTest(name=name):
                status, headers, body = self.request("/assets/" + name, raw=True)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "text/css; charset=utf-8")
                self.assertEqual(body, Path("docs/site-assets", name).read_bytes())

    def test_footer_links_are_the_documentation_footer_table_in_order(self):
        project = tomllib.loads(Path("docs/site-assets/zensical.toml").read_text())["project"]
        self.assertIn("footer", project.get("extra", {}))
        footer = project["extra"]["footer"]
        expected = [
            footer["contact_url"],
            *(link["url"] for link in footer["agencies"]),
            *(link["url"] for link in footer["policies"]),
        ]
        _, _, page = self.request("/")
        rendered = page.split('<footer class="nci-footer">', 1)[1]
        self.assertEqual(re.findall(r'href="(https://[^"]+)"', rendered), expected)
        self.assertIn(
            '<a href="https://github.com/CBIIT/nci-sip-mcp/issues">Contact project maintainers</a>',
            rendered,
        )

    def test_assets_expose_only_reviewed_fonts_and_their_licences(self):
        status, _, body = self.request("/assets/poppins-OFL.txt")
        self.assertEqual(status, 200)
        self.assertIn("SIL OPEN FONT LICENSE", body)
        for path in ("/assets/../../pyproject.toml", "/assets/evidence.sqlite", "/assets/"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request("/assets/open-sans.ttf?path=private")[0], 400)

    def test_only_the_portal_stylesheets_are_served_not_any_css_file(self):
        # site.css exists beside the portal's stylesheets but belongs to the documentation site.
        for path in ("/assets/site.css", "/assets/nope.css", "/assets/../site.css"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)

    def test_unreadable_assets_report_repair_without_disclosing_filesystem_details(self):
        with patch("pathlib.Path.read_bytes", side_effect=OSError("PRIVATE-CANARY")):
            for name in ("open-sans.ttf", "ncids.css"):
                with self.subTest(name=name):
                    status, _, body = self.request("/assets/" + name)
                    self.assertEqual(status, 503)
                    self.assertIn("Local assets unavailable", body)
                    self.assertIn(
                        "<p>Restore the reviewed local assets (stylesheets and typography) "
                        "or rebuild the companion image.</p>",
                        body,
                    )
                    self.assertNotIn("PRIVATE-CANARY", body)
                    self.assertNotIn("Check the local evidence store", body)

    def test_history_and_filtered_results_are_accessible_without_login(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("Validation history", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        status, _, body = self.request("/runs/" + "1" * 32 + "?tool=lookup")
        self.assertEqual(status, 200)
        self.assertIn("1 of 2 cases", body)
        self.assertIn("Origin unverified", body)

    def test_local_help_explains_result_limits_and_contextual_links_resolve(self):
        status, _, help_page = self.request("/help")
        self.assertEqual(status, 200)
        for anchor in ("getting-started", "run-status", "acceptance", "provenance", "benchmarks"):
            with self.subTest(anchor=anchor):
                self.assertIn(f'id="{anchor}"', help_page)
        with self.subTest(section="configuration"):
            configuration = help_page.partition('<section id="configuration">')[2]
            configuration = configuration.partition("</section>")[0]
            self.assertIn("captured at startup", configuration)
            self.assertIn("A proposal is not saved or applied:", configuration)
            self.assertIn("restart, replica coordination and rollback.", configuration)
        self.assertIn("No login is required locally", help_page)
        self.assertIn("p95", help_page)
        self.assertIn("not proof of live-service readiness", help_page)
        _, _, history = self.request("/")
        self.assertIn('href="/help#run-status"', history)
        self.assertIn('href="/help#getting-started"', history)
        _, _, run = self.request("/runs/" + "1" * 32)
        self.assertIn('href="/help#acceptance"', run)
        self.assertIn('href="/help#provenance"', run)

    def test_host_rebinding_and_mutations_are_rejected(self):
        status, _, body = self.request("/", headers={"Host": "attacker.invalid"})
        self.assertEqual(status, 403)
        self.assertNotIn("Validation history", body)
        status, _, _ = self.request("/", method="POST")
        self.assertEqual(status, 405)

    def test_unknown_run_path_and_duplicate_filter_fail_explicitly(self):
        for path, expected in (
            ("/runs/" + "2" * 32, 404),
            ("/../../etc/passwd", 404),
            ("/runs/" + "1" * 32 + "?tool=a&tool=b", 400),
        ):
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertEqual(status, expected)
                self.assertNotIn("Traceback", body)

    def test_health_and_csp_do_not_expose_evidence_or_enable_external_scripts(self):
        status, headers, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, '{"status":"ok","deployment":"local-only"}')
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_bad_filters_and_absolute_targets_are_rejected(self):
        for path in (
            "http://example.org/",
            "/" + "a" * 2050,
            "/runs/" + "1" * 32 + "?unknown=a",
            "/compare?left=missing",
        ):
            with self.subTest(path=path[:80]):
                status, _, _ = self.request(
                    path, headers={"Host": f"127.0.0.1:{self.server.server_port}"}
                )
                self.assertEqual(status, 400)

    def test_comparison_route_preserves_wrong_kind_error(self):
        status, _, body = self.request("/compare?left=" + "1" * 32 + "&right=" + "1" * 32)
        self.assertEqual(status, 200)
        self.assertIn("Comparison unavailable", body)

    def test_storage_failure_is_unavailable_not_empty_history(self):
        with patch.object(
            self.store, "history", side_effect=sqlite3.OperationalError("PRIVATE-CANARY")
        ):
            status, _, body = self.request("/")
        self.assertEqual(status, 503)
        self.assertIn("Evidence unavailable", body)
        self.assertNotIn("PRIVATE-CANARY", body)

    def test_corrupted_stored_json_is_not_misreported_as_a_caller_filter_error(self):
        with closing(sqlite3.connect(self.store.path)) as connection, connection:
            connection.execute("UPDATE runs SET projection='invalid JSON'")
        status, _, body = self.request("/runs/" + "1" * 32)
        self.assertEqual(status, 503)
        self.assertIn("Evidence unavailable", body)

    def test_non_record_history_json_reports_storage_failure(self):
        with closing(sqlite3.connect(self.store.path)) as connection, connection:
            connection.execute("UPDATE runs SET summary='[]'")
        status, _, body = self.request("/")
        self.assertEqual(status, 503)
        self.assertNotIn("No recorded attempt", body)

    def test_interrupted_without_report_shows_unknown_cases_not_zero_successes(self):
        self.store.import_bundle(run_bundle("2" * 32, "interrupted"))
        status, _, body = self.request("/runs/" + "2" * 32)
        self.assertEqual(status, 200)
        self.assertIn("No report was produced", body)
        self.assertIn("2 of 2 cases", body)
        self.assertIn("unknown", body)


class PortalJobNavigationHTTPTest(PortalHTTPFixture):
    def test_job_page_links_recorded_results_only_after_validated_evidence_exists(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        store = EvidenceStore(root / "results.sqlite")
        jobs = JobController(
            root / "jobs",
            execute=lambda *_: {"state": "completed", "exit_code": 0, "reason": None},
            commit=lambda: "a" * 40,
        )
        self.addCleanup(jobs.close)
        self.start_server(create_server(store, port=0, jobs=jobs))

        run_id = "1" * 32
        jobs.submit(run_id, "acceptance-http-fixture")
        path = f"/jobs/{run_id}"
        href = f'href="/runs/{run_id}"'
        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        self.assertNotIn(href, page)
        self.assertNotIn("View recorded results", page)

        store.import_bundle(run_bundle(run_id=run_id))

        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        self.assertIn(f"{href}>View recorded results</a>", page)
