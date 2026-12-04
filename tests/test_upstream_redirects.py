"""Upstream redirects stop at the invocation boundary after one real wire request."""

import json
from collections import defaultdict
from functools import partial
from itertools import product

from nci_sip_mcp.audit import audited
from nci_sip_mcp.bounds import Budget, budgeted, deadline_scope
from nci_sip_mcp.cadsr import DATA_API, EXPORT_FOLDER, VM_MATCH, CaDSRClient
from nci_sip_mcp.config import Settings
from nci_sip_mcp.invocation import call
from nci_sip_mcp.traffic_identity import product_user_agent
from test_http_client import Reply, ServerTestCase

CREDENTIAL = "fixture-user:fixture-pass"
AUTHORIZATION = "Basic Zml4dHVyZS11c2VyOmZpeHR1cmUtcGFzcw=="
PATHS = {"json": f"{DATA_API}/DataElement/1", "match": VM_MATCH, "export": EXPORT_FOLDER}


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
