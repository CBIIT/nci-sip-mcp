"""POST and explicit export text use the existing bounded, audited HTTP path."""

import json
import tempfile
import unittest
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from functools import partial
from io import BytesIO
from itertools import product
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs
from urllib.request import Request
from urllib.response import addinfourl

from fakes import concept, terminology_row
from nci_sip_mcp import http_client
from nci_sip_mcp.audit import audited
from nci_sip_mcp.bounds import Budget, budgeted, deadline_scope
from nci_sip_mcp.cadsr import DATA_API, EXPORT_FOLDER, VM_MATCH, CaDSRClient
from nci_sip_mcp.config import BASE_URL_VARIABLES, Settings
from nci_sip_mcp.context import Context, HashingEmbeddingProvider
from nci_sip_mcp.errors import PlatformError, correlated
from nci_sip_mcp.http_client import (
    UpstreamRejectedError,
    UpstreamTooLargeError,
    UpstreamUnavailableError,
)
from nci_sip_mcp.invocation import call
from nci_sip_mcp.models import live_provenance
from nci_sip_mcp.registry import OPERATIONS, ToolSpec, invoke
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
        query = 'SELECT ?x WHERE { ?x ?p "alpha & beta / λ + %" } LIMIT 2'
        with correlated("form-call"):
            result = client.post_form(
                "/sparql",
                {"query": query},
                accept="application/sparql-results+json",
                replay_safe=True,
            )
        self.assertEqual(result, {"results": {"bindings": []}})
        self.assertEqual(server.bodies[0], server.bodies[1])
        self.assertEqual(parse_qs(server.bodies[0].decode()), {"query": [query]})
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

    def test_json_post_sends_the_body_and_headers_once_on_failure(self):
        server = self.serve(Reply(503), Reply(body=b'{"matches": []}'))
        client = self.client(server)
        body = {"entity": "alpha & beta / λ", "entityUserTip": "exact text"}
        with correlated("post-call"), self.assertRaises(UpstreamUnavailableError) as raised:
            client.post_json("/match", body, headers={"matchLimit": "7"})
        self.assertEqual(raised.exception.details, {"surface": "evs", "attempts": 1, "status": 503})
        self.assertEqual(server.bodies, [json.dumps(body).encode()])
        ((_, headers),) = server.seen
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["accept"], "application/json")
        self.assertEqual(headers["matchlimit"], "7")
        self.assertEqual(headers["x-correlation-id"], "post-call")
        self.assertEqual(self.waits, [])

    def test_unidentified_form_post_does_not_retry_even_with_query_text(self):
        server = self.serve(Reply(503))
        with self.assertRaises(UpstreamUnavailableError) as raised:
            self.client(server).post_form(
                "/sparql", {"query": "SELECT * {}"}, accept="application/json"
            )
        self.assertEqual(raised.exception.details, {"surface": "evs", "attempts": 1, "status": 503})
        self.assertEqual(len(server.seen), 1)
        self.assertEqual(self.waits, [])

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
                with (
                    self.assertLogs("nci_sip_mcp", level="DEBUG") as logs,
                    self.assertRaises(error),
                ):
                    client.get_text("/exports/")
                rows = [json.loads(row.getMessage()) for row in logs.records]
                self.assertEqual([(r["attempt"], r["failure"]) for r in rows], [(1, failure)])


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
                origin = "different_origin" if cross_origin else "same_origin"
                self.assert_refused(status, kind, location, target, redirectTarget=origin)

    def test_missing_location_is_omitted_and_unusable_location_is_withheld(self) -> None:
        withheld = {"withheld": ["redirectTarget"]}
        for location, extra in (
            (None, {}),
            ("http://[private-invalid-host", withheld),
            ("file:///private-redirect-target", withheld),
        ):
            with self.subTest(location=location):
                self.assert_refused(302, "json", location, self.serve(), **extra)

    def test_only_a_redirect_status_hides_the_message_and_reports_a_target(self) -> None:
        for status, message, extra in (
            (399, "", {"redirectTarget": "same_origin"}),
            (400, "no such item", {}),
        ):
            with self.subTest(status=status):
                reply = Reply(status, b'{"message": "no such item"}', {"Location": "/other"})
                client = self.client(self.serve(reply), label="caDSR")
                error = self.failure(client, UpstreamRejectedError)
                self.assertEqual(error.body_message, message)
                self.assertEqual(
                    error.details, {"surface": "cadsr", "status": status, "attempts": 1, **extra}
                )

    def assert_refused(self, status: int, kind: str, location: str | None, target, **extra) -> None:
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
        waits = []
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
        self.assertEqual(
            error["details"], {"surface": "cadsr", "status": status, "attempts": 1, **extra}
        )
        self.assertTrue(
            error["message"].endswith(
                "Check the configured base URL and credentials for this upstream."
            )
        )
        self.assertNotIn("private-", json.dumps(result))
        self.assertEqual([path for path, _ in source.seen], [PATHS[kind]])
        self.assertEqual(target.seen, [])
        self.assertEqual(waits, [])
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


class UpstreamModeProvenanceTest(ServerTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.element = {
            "publicId": "2200604",
            "version": "4.0",
            "longName": "Age",
            "workflowStatus": "RELEASED",
            "registrationStatus": "Qualified",
            "dateModified": "2026-08-25",
        }

    def context(self, server, mode):
        return Context(
            Settings(
                data_dir=self.path,
                upstream_mode=mode,
                evs_max_attempts=1,
                **dict.fromkeys(BASE_URL_VARIABLES, server.url),
            ),
            embedding_provider=HashingEmbeddingProvider(),
        )

    def test_upstream_mode_changes_only_the_serving_label_of_a_repeated_read(self):
        """Given the same loopback CDE, registry reads label their configured mode, not the URL."""
        reply = Reply(body=json.dumps({"DataElement": self.element}).encode())
        server = self.serve(reply, reply, reply)
        when = "2026-12-04T00:00:00Z"
        for mode in ("fixture", "live", "fixture"):
            with (
                self.subTest(mode=mode),
                patch("nci_sip_mcp.models.utc_now_iso", return_value=when),
            ):
                result = invoke(
                    self.context(server, mode),
                    "get_data_element",
                    publicId="2200604",
                    version="4.0",
                    _correlation_id="mode-call",
                )
                self.assertNotIn("error", result, result)
                self.assertEqual(result["provenance"]["servedBy"], mode)
                self.assertEqual(
                    result,
                    self.element
                    | {
                        "provenance": {
                            "release": {"registry": "cadsr"},
                            "source": "cadsr_rest",
                            "servedBy": mode,
                            "retrievedAt": when,
                            "correlationId": "mode-call",
                            "sourceUri": server.url + DATA_API + "/DataElement/2200604?version=4.0",
                            "upstream": {
                                "publicId": "2200604",
                                "version": "4.0",
                                "dateModified": "2026-08-25",
                            },
                        }
                    },
                )
        self.assertEqual(len(server.seen), 3)

    def test_an_index_populated_in_fixture_mode_still_serves_index_fallback(self):
        rows = Reply(body=json.dumps([terminology_row()]).encode())
        server = self.serve(
            rows, Reply(body=json.dumps([concept("C3262", "Neoplasm")]).encode()), rows, Reply(503)
        )
        context = self.context(server, "fixture")
        manifest = invoke(context, "index_codes", ["C3262"])
        self.assertEqual(manifest["provenance"]["servedBy"], "index")
        fallback = invoke(context, "lookup", "C3262")
        self.assertEqual(fallback["provenance"]["servedBy"], "index")
        self.assertEqual(fallback["provenance"]["source"], "evs_index")
        self.assertEqual(fallback["fallback"]["reason"], "upstream_unavailable")
        self.assertNotIn("sourceUri", fallback["provenance"])
        self.assertNotIn("upstream", fallback["provenance"])

    def test_concurrent_contexts_keep_their_own_upstream_modes(self):
        reply = Reply(body=json.dumps({"DataElement": self.element}).encode())
        server = self.serve(reply, reply)
        contexts = {mode: self.context(server, mode) for mode in ("fixture", "live")}
        barrier = Barrier(2)

        def read(mode):
            context = contexts[mode]
            fetch = context.cadsr.get_data_element

            def overlap(*args, **kwargs):
                barrier.wait(timeout=10)
                return fetch(*args, **kwargs)

            with patch.object(context.cadsr, "get_data_element", side_effect=overlap):
                return invoke(context, "get_data_element", publicId="2200604")

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(read, ("fixture", "live")))
        self.assertEqual([r["provenance"]["servedBy"] for r in results], ["fixture", "live"])

    def test_a_failed_nested_fixture_call_restores_the_live_call(self):
        server = self.serve()
        fixture = self.context(server, "fixture")

        def outer(context: Context):
            child = invoke(fixture, "get_data_element", publicId="invalid")
            return {
                "child": child,
                "provenance": live_provenance({"registry": "cadsr"}, "cadsr_rest"),
            }

        spec = ToolSpec(outer, "cadsr", dict, False)
        with patch.dict(OPERATIONS, {spec.operation: spec}):
            result = invoke(self.context(server, "live"), spec.operation)
        self.assertEqual(result["child"]["error"]["code"], "invalid_request")
        self.assertEqual(result["provenance"]["servedBy"], "live")
        self.assertEqual(server.seen, [])
