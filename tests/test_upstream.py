import json
import unittest

from nci_sip_mcp.errors import PlatformError
from nci_sip_mcp.upstream import parse_upstream_json

OUTCOME = {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "x"}]}


def body(value):
    return json.dumps(value).encode()


class ParseUpstreamJsonTest(unittest.TestCase):
    def details(self, payload):
        with self.assertRaises(PlatformError) as raised:
            parse_upstream_json(payload, "EVS /x")
        return raised.exception.details

    def failure(self, payload):
        with self.assertRaises(PlatformError) as raised:
            parse_upstream_json(payload, "EVS /api/v1/version")
        self.assertEqual(raised.exception.code, "upstream_unavailable")
        return raised.exception.message

    def test_json_content_preserves_values_and_empty_results(self):
        for value in ({"version": "1"}, {"score": 0.25}, [], [{"code": "C1"}], "text", None):
            with self.subTest(value=value):
                self.assertEqual(parse_upstream_json(body(value), "EVS /x"), value)

        self.assertEqual(parse_upstream_json(b'{"concepts": []}', "EVS /x"), {"concepts": []})

    def test_html_failure_names_classification_source_and_next_step(self):
        for page in (b"<html></html>", b"  \n<!DOCTYPE html><title>x</title>"):
            with self.subTest(page=page):
                self.assertEqual(
                    self.failure(page),
                    "EVS /api/v1/version answered with an HTML page instead of JSON. "
                    "Retry later; if it persists, check that the platform's base URL "
                    "is the right one.",
                )

        self.assertEqual(self.details(b"<html>"), {"surface": "evs"})

    def test_text_that_is_not_json(self):
        for payload in (b"", b"not json", b"\xff\xfe\x00"):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.failure(payload),
                    "EVS /api/v1/version answered with invalid JSON instead of JSON. "
                    "Retry later; if it persists, check that the platform's base URL "
                    "is the right one.",
                )

    def test_exponents_that_overflow_to_nonfinite_values_are_refused_as_invalid_json(self):
        for payload in (b"1e400", b'{"value": 1e400}'):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.failure(payload),
                    "EVS /api/v1/version answered with invalid JSON instead of JSON. "
                    "Retry later; if it persists, check that the platform's base URL "
                    "is the right one.",
                )

    def test_a_webmethods_error_envelope_uses_server_owned_wording(self):
        # E is an error, A an abort. An empty list beside either is no result.
        for kind, content in (("E", None), ("A", None), ("E", []), ("A", [])):
            with self.subTest(kind=kind, content=content):
                envelope = {"items": content, "apiResponse": {"type": kind, "message": "bad id"}}
                self.assertEqual(
                    self.failure(body(envelope)),
                    "EVS /api/v1/version answered with a webMethods error envelope in a success "
                    "response. Retry later; if it persists, check that the platform's base URL is "
                    "the right one.",
                )
                self.assertEqual(self.details(body(envelope)), {"surface": "evs"})

    def test_a_webmethods_envelope_that_is_not_an_error_is_content(self):
        for kind in ("S", "W", None):
            with self.subTest(kind=kind):
                payload = {"apiResponse": {"type": kind}, "items": []}

                self.assertEqual(parse_upstream_json(body(payload), "x"), payload)

    def test_fhir_error_or_fatal_issue_is_not_hidden_by_valid_or_malformed_siblings(self):
        for severity in ("error", "fatal"):
            with self.subTest(sibling="information", severity=severity):
                issues = [{"severity": "information"}, {"severity": severity}]
                outcome = {**OUTCOME, "issue": issues}
                self.assertIn("OperationOutcome", self.failure(body(outcome)))

        for malformed in ([], {}, ["error"], {"severity": "fatal"}):
            with self.subTest(malformed=malformed):
                malformed_issue = {"severity": malformed}
                for severity in ("error", "fatal"):
                    outcome = {**OUTCOME, "issue": [malformed_issue, {"severity": severity}]}
                    self.assertIn("OperationOutcome", self.failure(body(outcome)))
                without_error = {**OUTCOME, "issue": [malformed_issue]}
                self.assertEqual(parse_upstream_json(body(without_error), "EVS /x"), without_error)

    def test_non_outcome_issue_lists_and_outcomes_without_errors_are_content(self):
        for issues in ([{"severity": "warning"}], [], "oops", [7]):
            with self.subTest(issues=issues):
                outcome = {**OUTCOME, "issue": issues}
                self.assertEqual(parse_upstream_json(body(outcome), "x"), outcome)

        for payload in (
            {"issue": [{"severity": "error"}]},
            {"resourceType": "Bundle", "issue": [{"severity": "error"}]},
            {**OUTCOME, "issue": [{"severity": "information"}]},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(parse_upstream_json(body(payload), "x"), payload)
