"""Result pages explain provenance and incompleteness without JavaScript or raw evidence."""

import unittest
from unittest.mock import patch

from scripts.benchmark_records import PHASE_LABELS
from scripts.portal_configuration import LocalConfiguration
from scripts.portal_configuration_views import configuration_page
from scripts.portal_help import help_page
from scripts.portal_job_views import jobs_page
from scripts.portal_views import (
    GATE_STATUS_UNRECORDED,
    GATES_UNRUN_LABELS,
    comparison_page,
    history_page,
    page,
    run_page,
)
from scripts.site_assets import Footer, FooterLink

from test_evidence_acceptance import missing_report, project, report
from test_evidence_benchmark import project as benchmark_projection
from test_evidence_benchmark import selected_projection


class PortalViewsTest(unittest.TestCase):
    def test_navigation_identifies_current_section_and_brand_returns_home(self):
        pages = (
            (history_page([]), "/"),
            (jobs_page([], ()), "/jobs"),
            (configuration_page(LocalConfiguration(None))[1], "/configuration"),
            (help_page(), "/help"),
        )
        for html, current in pages:
            with self.subTest(current=current):
                self.assertIn('<a class="brand" href="/">NCI SI · Validation</a>', html)
                navigation = html.split('<nav aria-label="Main">', 1)[1].split("</nav>", 1)[0]
                self.assertEqual(navigation.count('aria-current="true"'), 1)
                self.assertIn(f'href="{current}" aria-current="true"', navigation)

    def test_every_page_exposes_nci_policies_and_ordered_agency_links(self):
        html = page("Run checks", "<p>Content</p>")
        footer = html.split('<footer class="nci-footer">', 1)[1]
        for label in (
            "Disclaimer Policy",
            "Accessibility",
            "FOIA",
            "HHS Vulnerability Disclosure",
            "Privacy and Security",
            "Back to top",
        ):
            self.assertIn(label, footer)
        agencies = [
            "U.S. Department of Health and Human Services",
            "National Institutes of Health",
            "National Cancer Institute",
            "USA.gov",
        ]
        agency_links = footer.split('aria-label="Government agencies"', 1)[1].split("</nav>", 1)[0]
        positions = [agency_links.index(label) for label in agencies]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('class="usa-skipnav skip" href="#main"', html)
        self.assertNotIn("An official website of the United States government", html)

    def test_footer_labels_and_urls_are_escaped(self):
        link = FooterLink('A&B "<x>"', 'https://example.test/?a=1&b="2"')
        footer = Footer(link.url, (link,), (link,))
        with patch("scripts.portal_views.FOOTER", footer):
            html = page("Run checks", "<p>Content</p>").split('<footer class="nci-footer">', 1)[1]
        self.assertIn(
            '<a href="https://example.test/?a=1&amp;b=&quot;2&quot;">'
            "Contact project maintainers</a>",
            html,
        )
        self.assertIn(
            '<li><a href="https://example.test/?a=1&amp;b=&quot;2&quot;">'
            "A&amp;B &quot;&lt;x&gt;&quot;</a></li>",
            html,
        )
        self.assertNotIn("<x>", html)

    def test_the_contact_link_points_at_the_project_issue_tracker(self):
        footer = page("Run checks", "<p>Content</p>").split('<footer class="nci-footer">', 1)[1]
        self.assertIn(
            '<a href="https://github.com/CBIIT/nci-sip-mcp/issues">Contact project maintainers</a>',
            footer,
        )

    def record(self, evidence):
        return {
            "sequence": 1,
            "checksum": "a" * 64,
            "origin": "local-import-unverified",
            "evidence": evidence,
        }

    def test_empty_history_says_no_attempt_instead_of_zero_passes(self):
        html = history_page([])
        self.assertIn("No recorded attempt", html)
        self.assertIn("No complete evidence", html)
        self.assertNotIn("View run", html)
        self.assertIn("Import your first report", html)

    def test_history_distinguishes_latest_interruption_from_earlier_complete_evidence(self):
        rows = [
            {
                "run_id": "2" * 32,
                "sequence": 2,
                "kind": "acceptance",
                "state": "interrupted",
                "inventory_complete": False,
                "mode": None,
            },
            {
                "run_id": "1" * 32,
                "sequence": 1,
                "kind": "acceptance",
                "state": "completed",
                "inventory_complete": True,
                "mode": "fixture",
            },
        ]
        html = history_page(rows)
        self.assertIn("Latest attempt", html)
        self.assertIn("Latest complete evidence", html)
        self.assertIn("interrupted", html)
        self.assertIn("fixture", html)
        self.assertIn("not a PASS verdict", html)
        self.assertIn("View run 2", html)
        self.assertIn("Interrupted", html)

    def test_tool_and_story_filters_keep_native_verdict_and_show_count(self):
        record = {
            "sequence": 1,
            "checksum": "a" * 64,
            "origin": "local-import-unverified",
            "evidence": project(),
        }
        html = run_page(record, tool="lookup", story="find-a-concept")
        self.assertIn("1 of 2 cases", html)
        self.assertIn("PASS", html)
        self.assertIn("Origin unverified", html)
        self.assertIn("Server identity not independently verified", html)
        self.assertIn("Inventory complete", html)
        self.assertIn("Runner source commit", html)
        self.assertNotIn("inventory_complete", html)
        self.assertIn('<form method="get"', html)
        self.assertNotIn("test_example.py", html)

    def test_unmatched_filter_reports_no_rows_without_changing_evidence(self):
        record = {
            "sequence": 1,
            "checksum": "a" * 64,
            "origin": "local-import-unverified",
            "evidence": project(),
        }
        html = run_page(record, tool='"><script>CANARY</script>')
        self.assertIn("0 of 2 cases", html)
        self.assertNotIn("<script>CANARY", html)
        self.assertIn("&lt;script&gt;CANARY", html)

    def test_a_fresh_partial_run_shows_cases_but_no_tool_verdicts(self):
        native = report() | {
            "run": {"exit_status": 1, "selected": 2, "finished": 1, "worker_crashes": 0}
        }
        del native["tests"]["tests/test_example.py::test_protocol"]
        evidence = project(native, state="failed", exit_code=1)
        html = run_page(self.record(evidence), tool="lookup")

        self.assertFalse("Tool verdicts" in html, "Incomplete run exposed tool verdicts")
        self.assertIn(
            "Incomplete run; selected cases without an outcome: 1; no verdict shown", html
        )
        self.assertIn("<caption>Acceptance cases</caption>", html)
        self.assertIn("<td>passed</td>", html)
        self.assertIn("1 of 2 cases", html)
        self.assertNotIn("<td>PASS</td>", html)
        self.assertNotIn("No report was produced", html)

    def test_an_absent_report_is_named_on_the_run_page(self):
        html = run_page(self.record(missing_report()))
        self.assertIn("No report was produced", html)
        self.assertNotIn("<caption>Tool verdicts</caption>", html)

    def test_an_older_partial_report_names_a_reason(self):
        native = report()
        del native["run"], native["completion"]
        del native["tests"]["tests/test_example.py::test_protocol"]
        html = run_page(self.record(project(native, state="failed", exit_code=1)))
        self.assertIn(
            "selected cases without an outcome: 1; no verdict shown. completion unrecorded.", html
        )

    def test_a_complete_failing_run_keeps_its_tool_verdicts(self):
        native = report() | {
            "run": {"exit_status": 1, "selected": 2, "finished": 2, "worker_crashes": 0}
        }
        native["tests"]["tests/test_example.py::test_lookup"]["outcome"] = "failed"
        native["tools"]["lookup"].update(outcome="FAIL", counts={"failed": 1})
        evidence = project(native, state="failed", exit_code=1)
        self.assertTrue(evidence["inventory_complete"])
        html = run_page(self.record(evidence))
        self.assertIn("<caption>Tool verdicts</caption>", html)
        self.assertIn("<td>FAIL</td>", html)
        self.assertNotIn("no verdict shown", html)

    def test_crashed_interrupted_or_runner_failed_runs_have_no_verdict_even_with_all_cases(self):
        for status, crashes, completion, reason in (
            (1, 1, "completed", "worker crashes: 1"),
            (2, 0, "completed", "run exit status: 2"),
            (1, 0, "runner-failed", "runner failed"),
        ):
            native = report() | {
                "run": {
                    "exit_status": status,
                    "selected": 2,
                    "finished": 2,
                    "worker_crashes": crashes,
                },
                "completion": completion,
            }
            with self.subTest(reason=reason):
                html = run_page(self.record(project(native, state="failed", exit_code=status)))
                self.assertFalse("Tool verdicts" in html, "Incomplete run exposed tool verdicts")
                self.assertTrue(reason in html, "The page must name the run completion failure")
                self.assertIn("selected cases without an outcome: 0; no verdict shown", html)
                self.assertIn("<caption>Acceptance cases</caption>", html)
                self.assertNotIn("<td>PASS</td>", html)

    def test_a_complete_fresh_run_keeps_its_tool_verdicts(self):
        native = report() | {
            "run": {"exit_status": 0, "selected": 2, "finished": 2, "worker_crashes": 0}
        }
        html = run_page(self.record(project(native)))
        self.assertIn("<caption>Tool verdicts</caption>", html)
        self.assertIn("<td>PASS</td>", html)
        self.assertNotIn("no verdict shown", html)

    def test_a_verdict_decided_by_unrun_gates_says_so(self):
        # Since #265 an unrun gate leaves a tool INCOMPLETE; an earlier harness recorded PASS.
        gate = "tests/test_example.py::test_protocol"
        for recorded, gate_outcome, shown in (
            ("PASS", "skipped", "PASS (gates not run; recorded by an earlier harness)"),
            ("INCOMPLETE", "skipped", "INCOMPLETE (gates not run)"),
            ("PASS", "not_live", "PASS"),
            ("PASS", "passed", "PASS"),
        ):
            native = report()
            native["tests"][gate]["outcome"] = gate_outcome
            native["unrun_gates"] = [] if gate_outcome == "passed" else [gate]
            native["tools"]["lookup"]["outcome"] = recorded
            with self.subTest(recorded=recorded, gate=gate_outcome):
                html = run_page(self.record(project(native)))
                self.assertIn(f"<td>{shown}</td>", html)

    def test_the_help_page_explains_every_gate_label_the_dashboard_shows(self):
        html = help_page()
        for label in (*GATES_UNRUN_LABELS.values(), GATE_STATUS_UNRECORDED):
            with self.subTest(label=label):
                self.assertIn(label, html)

    def test_a_failing_tool_keeps_its_verdict_when_a_gate_did_not_run(self):
        native = report()
        gate = "tests/test_example.py::test_protocol"
        native["tests"][gate]["outcome"] = "skipped"
        native["unrun_gates"] = [gate]
        native["tests"]["tests/test_example.py::test_lookup"]["outcome"] = "failed"
        native["tools"]["lookup"].update(outcome="FAIL", counts={"failed": 1})
        html = run_page(self.record(project(native)))
        self.assertIn("<td>FAIL</td>", html)
        self.assertNotIn("gates not run", html)

    def test_a_pass_stored_without_its_gate_status_says_so(self):
        # A projection stored before the gate status was projected cannot tell; it says so.
        evidence = project(report())
        del evidence["tools"]["lookup"]["gates_unrun"]
        html = run_page(self.record(evidence))
        self.assertIn("<td>PASS (gate status not recorded)</td>", html)
        for outcome in ("INCOMPLETE", "FAIL"):
            with self.subTest(outcome=outcome):
                evidence["tools"]["lookup"]["outcome"] = outcome
                html = run_page(self.record(evidence))
                self.assertIn(f"<td>{outcome}</td>", html)
                self.assertNotIn("not recorded", html)

    def test_unverified_legacy_report_has_no_results_or_pass_claim(self):
        record = {
            "sequence": 1,
            "checksum": "a" * 64,
            "origin": "local-import-unverified",
            "evidence": {
                "run_id": "1" * 32,
                "kind": "acceptance",
                "state": "unverified",
                "inventory_complete": False,
            },
        }
        html = run_page(record)
        self.assertIn("Original inventory unavailable", html)
        self.assertNotIn("PASS", html)

    def test_benchmark_latency_always_has_error_and_sample_counts(self):
        html = run_page(self.record(benchmark_projection()))
        self.assertIn("Samples", html)
        self.assertIn("Errors", html)
        self.assertIn("<td>2</td><td>1</td><td>10.00</td><td>30.00</td>", html)
        self.assertIn("Low sample counts", html)
        self.assertIn("unknown blocks comparison", html)

    def test_latency_display_rounds_without_changing_original_measurements(self):
        evidence = benchmark_projection()
        summary = evidence["cases"][0]["warm"]["summary"]
        summary["p50Ms"] = 16.230375040322542
        summary["p95Ms"] = None
        html = run_page(self.record(evidence))
        self.assertIn("<td>16.23</td><td>unknown</td>", html)
        self.assertNotIn("16.230375040322542", html)
        self.assertEqual(summary["p50Ms"], 16.230375040322542)

    def test_wide_result_tables_have_named_keyboard_scroll_regions(self):
        html = run_page(self.record(benchmark_projection()))
        self.assertIn('tabindex="0" role="region" aria-label="Benchmark measurements"', html)
        self.assertIn("<caption>Benchmark measurements</caption>", html)
        self.assertIn('<th scope="col">Samples</th>', html)

    def test_http_results_label_client_sessions_and_show_excluded_warmup_errors(self):
        evidence = benchmark_projection()
        evidence["phase_labels"] = PHASE_LABELS
        evidence["cases"][0]["warmups"] = evidence["cases"][0]["warm"]
        html = run_page(self.record(evidence))
        self.assertIn("First call in new client session", html)
        self.assertIn("Warmed client session", html)
        self.assertIn("Warm-up (excluded from measured phases)", html)
        self.assertNotIn("<td>cold</td>", html)

    def test_unknown_fingerprints_block_comparison(self):
        record = self.record(benchmark_projection())
        html = comparison_page(record, record)
        self.assertIn("Comparison blocked", html)
        self.assertIn("unverified-selection", html)
        self.assertNotIn("Recorded fingerprints match", html)

    def test_matching_fingerprints_allow_descriptive_comparison_without_claiming_origin(self):
        record = self.record(selected_projection())
        html = comparison_page(record, record)
        self.assertIn("Recorded fingerprints match", html)
        self.assertIn("origin and server identity remain unverified", html)
        self.assertIn("Samples", html)

    def test_acceptance_records_cannot_be_compared_as_benchmarks(self):
        record = self.record(project())
        self.assertIn("Comparison unavailable", comparison_page(record, record))

    def test_history_offers_comparison_controls_without_javascript(self):
        html = history_page(
            [
                {
                    "run_id": "1" * 32,
                    "sequence": 3,
                    "kind": "benchmark",
                    "state": "completed",
                    "mode": "fixture",
                    "inventory_complete": True,
                }
            ]
        )
        self.assertIn('<form action="/compare" method="get">', html)
        self.assertIn('name="left"', html)
        self.assertIn('name="right"', html)
        self.assertIn('value="' + "1" * 32 + '"', html)
