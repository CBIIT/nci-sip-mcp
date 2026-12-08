"""HTTP request contracts at the receiver, policy admission and diagnostic boundaries."""

import hashlib
import json
from contextlib import contextmanager
from copy import copy

from fakes import ServerTestCase, captured, records
from nci_sip_mcp.errors import correlated
from test_http_client import BufferedPolicy


class FormAdmissionPolicy(BufferedPolicy):
    """Observe explicit form metadata before urllib can supply a default content type."""

    @contextmanager
    def request(self, request):
        with super().request(request):
            self.headers = {name.lower(): value for name, value in request.header_items()}
            self.body = request.data
            yield self


class SnapshotPolicy(BufferedPolicy):
    """Retain admitted transport while the caller-owned Request changes."""

    @contextmanager
    def request(self, request):
        with super().request(request):
            self.selected = copy(request)
            request.method = "POST"
            request.full_url = self.url.partition("?")[0] + "/changed"
            yield self


class HttpRequestContractsTest(ServerTestCase):
    def test_repeated_query_values_are_separately_encoded_without_losing_zero(self):
        # Given repeated values, zero and an omitted option, when JSON is requested,
        # then the receiver sees each encoded value separately and no absent option.
        server = self.serve()

        result = self.client(server).get_json(
            "/query", {"code": ["A B", "C+D", "é &"], "maxLevel": 0, "include": None}
        )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(
            [path for path, _ in server.seen],
            ["/query?code=A+B&code=C%2BD&code=%C3%A9+%26&maxLevel=0"],
        )

    def test_form_admission_receives_explicit_content_type_and_exact_encoded_bytes(self):
        # Given a policy that validates original headers, when a form is posted,
        # then it receives the explicit media type and bytes before transport defaults.
        server = self.serve()
        policy = FormAdmissionPolicy(server.url + "/form")
        client = self.client(server, request_policy=policy)

        result = client.post_form(
            "/form", {"name": "A B+C", "symbol": "é &"}, accept="application/json"
        )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(policy.headers.get("content-type"), "application/x-www-form-urlencoded")
        self.assertEqual(policy.headers.get("accept"), "application/json")
        self.assertEqual(policy.body, b"name=A+B%2BC&symbol=%C3%A9+%26")
        self.assertEqual(server.bodies, [b"name=A+B%2BC&symbol=%C3%A9+%26"])
        self.assertEqual([path for path, _ in server.seen], ["/form"])

    def test_diagnostics_describe_admitted_request_when_the_policy_mutates_its_request(self):
        # Given retained admission and a transport snapshot, when the Request changes,
        # then the receiver and diagnostics still describe the original successful GET.
        server = self.serve()
        policy = SnapshotPolicy(server.url + "/admitted?q=private+query")
        client = self.client(server, request_policy=policy)

        with correlated("request-snapshot"), captured() as stream:
            result = client.get_json("/admitted", {"q": "private query"})

        self.assertEqual(result, {"ok": True})
        self.assertEqual([path for path, _ in server.seen], ["/admitted?q=private+query"])
        self.assertEqual(server.bodies, [])
        (diagnostic,) = records(stream, "upstream_request")
        self.assertEqual(
            (
                diagnostic["method"],
                diagnostic["urlHash"],
                diagnostic["status"],
                diagnostic["failure"],
                diagnostic["attempt"],
                diagnostic["correlationId"],
            ),
            (
                "GET",
                hashlib.sha256(json.dumps(server.url + "/admitted").encode()).hexdigest(),
                200,
                None,
                1,
                "request-snapshot",
            ),
        )
