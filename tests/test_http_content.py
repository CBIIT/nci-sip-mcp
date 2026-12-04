"""POST and explicit export text use the existing bounded, audited HTTP path."""

import json
import unittest
from collections import defaultdict
from email.message import Message
from functools import partial
from io import BytesIO
from itertools import product
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs
from urllib.request import Request
from urllib.response import addinfourl

from nci_sip_mcp import http_client
from nci_sip_mcp.audit import audited
from nci_sip_mcp.bounds import Budget, budgeted, deadline_scope
from nci_sip_mcp.cadsr import DATA_API, EXPORT_FOLDER, VM_MATCH, CaDSRClient
from nci_sip_mcp.config import Settings
from nci_sip_mcp.errors import PlatformError, correlated
from nci_sip_mcp.http_client import (
    UpstreamRejectedError,
    UpstreamTooLargeError,
    UpstreamUnavailableError,
)
from nci_sip_mcp.invocation import call
from nci_sip_mcp.traffic_identity import product_user_agent
from test_http_client import Reply, ServerTestCase

CREDENTIAL = "fixture-user:fixture-pass"
# Mock credential for these tests; not a real secret (secret-scanning alert 2).
AUTHORIZATION = "Basic Zml4dHVyZS11c2VyOmZpeHR1cmUtcGFzcw=="
PATHS = {"json": f"{DATA_API}/DataElement/1", "match": VM_MATCH, "export": EXPORT_FOLDER}


class HttpContentTest(ServerTestCase):
    def test_form_retries_preserve_encoding_headers_and_request_accounting(self):
        server = self.serve(Reply(503), Reply(body=b'{"results": {"bindings": []}}'))
        client = self.client(server)
        records = []
        client.on_request = records.append
        query = 'SELECT ?x WHERE { ?x ?p "alpha & beta / λ + %" } LIMIT 2'
        with correlated("form-call"):
            result = client.post_form(
                "/sparql", {"query": query}, accept="application/sparql-results+json"
            )
        self.assertEqual(result, {"results": {"bindings": []}})
        self.assertEqual(server.bodies[0], server.bodies[1])
        self.assertEqual(parse_qs(server.bodies[0].decode()), {"query": [query]})
        self.assertEqual([(r.method, r.attempt) for r in records], [("POST", 1), ("POST", 2)])
        for _, headers in server.seen:
            self.assertEqual(headers["content-type"], "application/x-www-form-urlencoded")
            self.assertEqual(headers["accept"], "application/sparql-results+json")
            self.assertEqual(headers["x-correlation-id"], "form-call")

    def test_form_redirect_never_forwards_credentials_or_changes_method(self):
        target = self.serve(Reply(body=b"{}"))
        for location in ("/other", target.url + "/other"):
            with self.subTest(location=location):
                server = self.serve(Reply(302, headers={"Location": location}))
                client = self.client(server)
                client.credentials = {"Authorization": "fixture-only"}
                with self.assertRaises(UpstreamRejectedError) as raised:
                    client.post_form(
                        "/sparql",
                        {"query": "SELECT * {} LIMIT 2"},
                        accept="application/sparql-results+json",
                    )
                self.assertEqual(raised.exception.details["status"], 302)
                self.assertEqual(len(server.bodies), 1)
                self.assertEqual(target.seen, [])

    def test_form_responses_keep_the_size_bound_and_masked_errors(self):
        for reply, error in (
            (Reply(body=b"x" * 1001), UpstreamTooLargeError),
            (Reply(body=b'{"apiResponse":{"type":"E"}}'), PlatformError),
        ):
            with self.subTest(error=error):
                server = self.serve(reply)
                with self.assertRaises(error) as raised:
                    self.client(server).post_form(
                        "/sparql",
                        {"query": "SELECT * {} LIMIT 2"},
                        accept="application/sparql-results+json",
                    )
                self.assertTrue(raised.exception.details)
                self.assertEqual(len(server.bodies), 1)

    def test_post_redirect_never_changes_the_method_or_resubmits_the_body(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                server = self.serve(Reply(status, headers={"Location": "/other"}))
                with self.assertRaises(UpstreamRejectedError) as raised:
                    self.client(server).post_json("/match", {"entity": "x"})
                self.assertEqual(raised.exception.details["status"], status)
                self.assertEqual([path for path, _ in server.seen], ["/match"])
                self.assertEqual(len(server.bodies), 1)

    def test_post_retries_the_same_json_body_and_endpoint_headers(self):
        server = self.serve(Reply(503), Reply(body=b'{"matches": []}'))
        client = self.client(server)
        records = []
        client.on_request = records.append
        body = {"entity": "alpha & beta / λ", "entityUserTip": "exact text"}
        with correlated("post-call"):
            result = client.post_json("/match", body, headers={"matchLimit": "7"})
        self.assertEqual(result, {"matches": []})
        self.assertEqual(server.bodies, [json.dumps(body).encode()] * 2)
        self.assertEqual([(r.method, r.attempt) for r in records], [("POST", 1), ("POST", 2)])
        for _, headers in server.seen:
            self.assertEqual(headers["content-type"], "application/json")
            self.assertEqual(headers["accept"], "application/json")
            self.assertEqual(headers["matchlimit"], "7")
            self.assertEqual(headers["x-correlation-id"], "post-call")

    def test_post_keeps_masked_failures_as_errors(self):
        server = self.serve(Reply(body=b'{"apiResponse":{"type":"E"}}'))
        with self.assertRaises(PlatformError) as raised:
            self.client(server).post_json("/match", {"entity": "x"})
        self.assertEqual(raised.exception.code, "upstream_unavailable")
        self.assertEqual(len(server.bodies), 1)

    def test_text_is_explicit_and_retried_but_json_still_rejects_html(self):
        listing = b'<a href="file.zip">file.zip</a>'
        server = self.serve(Reply(503), Reply(body=listing), Reply(body=listing))
        client = self.client(server)
        self.assertEqual(client.get_text("/exports/"), listing.decode())
        with self.assertRaises(PlatformError) as raised:
            client.get_json("/api")
        self.assertEqual(raised.exception.code, "upstream_unavailable")
        self.assertEqual(
            [headers["accept"] for _, headers in server.seen],
            ["text/html", "text/html", "application/json"],
        )

    def test_text_has_the_same_size_bound_and_utf8_failure_is_audited(self):
        for reply, error, failure in (
            (Reply(body=b"x" * 1001), UpstreamTooLargeError, "too_large"),
            (Reply(body=b"\xff"), UpstreamUnavailableError, "unusable_response"),
        ):
            with self.subTest(failure=failure):
                client = self.client(self.serve(reply))
                records = []
                client.on_request = records.append
                with self.assertRaises(error):
                    client.get_text("/exports/")
                self.assertEqual([(r.attempt, r.failure) for r in records], [(1, failure)])


class UpstreamRedirectTest(ServerTestCase):
    def test_redirects_never_reach_a_target_or_retry_for_json_match_or_export(self) -> None:
        for status, kind, cross_origin in product(
            (300, 301, 302, 303, 304, 307, 308, 399),
            ("json", "match", "export"),
            (False, True),
        ):
            with self.subTest(status=status, kind=kind, cross_origin=cross_origin):
                target = self.serve()
                location = (target.url if cross_origin else "") + "/private-redirect-target"
                self.assert_refused(status, kind, location, target)

    def test_missing_or_unusable_location_does_not_change_the_status_refusal(self) -> None:
        for location in (None, "http://[private-invalid-host", "file:///private-redirect-target"):
            with self.subTest(location=location):
                self.assert_refused(302, "json", location, self.serve())

    def assert_refused(self, status: int, kind: str, location: str | None, target) -> None:
        headers = {} if location is None else {"Location": location}
        source = self.serve(Reply(status, body=b"", headers=headers))
        cadsr = CaDSRClient(
            Settings(
                cadsr_base_url=source.url,
                cadsr_ftp_url=source.url,
                cadsr_credential=CREDENTIAL,
            ),
            user_agent=product_user_agent(),
        )
        transport = {"json": cadsr.http, "match": cadsr.match_http, "export": cadsr.export_http}[
            kind
        ]
        requests, waits = [], []
        transport.on_request = requests.append
        transport.sleep = waits.append
        action = {
            "json": partial(cadsr.http.get_json, PATHS[kind]),
            "match": partial(cadsr.match_http.post_json, VM_MATCH, [{"entity": "fixture"}]),
            "export": partial(cadsr.export_http.get_text, EXPORT_FOLDER),
        }[kind]
        with (
            self.assertLogs("nci_sip_mcp", level="DEBUG") as diagnostics,
            budgeted(Budget(requests=1)),
            deadline_scope(60),
            audited("redirect-test", {}, {}, (CREDENTIAL, AUTHORIZATION)) as completion,
        ):
            result = call("redirect-test", lambda: {"content": action()})
            completion.result = result

        self.assertEqual(result.get("error", {}).get("code"), "upstream_unavailable")
        error = result["error"]
        self.assertEqual(error["details"], {"surface": "cadsr", "status": status, "attempts": 1})
        self.assertTrue(
            error["message"].endswith(
                "Check the configured base URL and credentials for this upstream."
            )
        )
        self.assertNotIn("private-", json.dumps(result))
        self.assertEqual([path for path, _ in source.seen], [PATHS[kind]])
        self.assertEqual(target.seen, [])
        self.assertEqual(waits, [])
        self.assertEqual(len(requests), 1)
        self.assertEqual(
            (requests[0].status, requests[0].attempt, requests[0].failure),
            (status, 1, "http_status"),
        )
        expected = {"json": AUTHORIZATION, "match": AUTHORIZATION, "export": None}[kind]
        self.assertEqual(source.seen[0][1].get("authorization"), expected)
        self.assertNotIn(CREDENTIAL, json.dumps(result))
        self.assertNotIn(AUTHORIZATION, json.dumps(result))
        events = defaultdict(list)
        for entry in diagnostics.records:
            row = json.loads(entry.getMessage())
            events[row["event"]].append(row)
        self.assertEqual([row["status"] for row in events["upstream_request"]], [status])
        self.assertEqual(
            [row["responseCode"] for row in events["call_completed"]], ["upstream_unavailable"]
        )
        self.assertEqual([row["outboundRequests"] for row in events["call_completed"]], [1])


class HttpsRedirectDispatchTest(unittest.TestCase):
    def test_registered_https_processor_refuses_before_dispatch(self) -> None:
        """HTTPS uses a separate urllib alias; HTTP receivers cannot guard that binding."""
        opener = http_client._OPENER
        processor = next(
            handler
            for handler in opener.process_response["https"]
            if isinstance(handler, http_client._RefuseRedirects)
        )
        request = Request("https://source.invalid/read")
        request.timeout = 5
        headers = Message()
        headers["Location"] = "https://target.invalid/must-not-arrive"
        with (
            addinfourl(BytesIO(b""), headers, request.full_url, code=302) as response,
            patch.object(opener, "open", return_value=response) as dispatched,
        ):
            response.msg = "Found"
            with self.assertRaises(HTTPError) as refused:
                processor.https_response(request, response)
            self.assertEqual(refused.exception.code, 302)
            dispatched.assert_not_called()
