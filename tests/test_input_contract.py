"""Caller-facing input and error contracts exercised through the MCP server."""

import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fakes import concept
from nci_sip_mcp.bounds import MAX_TRAVERSAL_REQUESTS
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evs_client import FakeResponse
from test_search_paging import reposition
from test_server import ServerFixture


class InputContractTest(ServerFixture):
    def test_hierarchy_continuations_keep_the_shared_request_bound(self):
        width = 10_001
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        requests = []

        def opened(request, _timeout):
            requests.append(request.full_url)
            self.assertLessEqual(len(requests), MAX_TRAVERSAL_REQUESTS)
            parts = urlsplit(request.full_url)
            self.assertEqual(parts.path, "/api/v1/concept/ncit_26.06e")
            codes = parse_qs(parts.query)["list"][0].split(",")
            rows = [
                concept(
                    code,
                    active=True,
                    children=[{"code": f"C{i}"} for i in range(2, width + 2)]
                    if code == "C1"
                    else [],
                )
                for code in codes
            ]
            return FakeResponse(json.dumps(rows).encode())

        with patch("nci_sip_mcp.http_client._open", side_effect=opened):
            failed, first = self.call(
                "get_concept_hierarchy", code="C1", direction="child", depth=1, limit=1
            )
            self.assertFalse(failed)
            self.assertEqual([row["code"] for row in first["nodes"]], ["C2"])
            requests.clear()
            failed, result = self.call(
                "get_concept_hierarchy",
                code="C1",
                direction="child",
                depth=1,
                limit=1,
                cursor=reposition(first["nextCursor"], 1_000_000),
            )
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "bound_exceeded")
        self.assertEqual(
            result["error"]["details"],
            {
                "bound": "requests",
                "limit": MAX_TRAVERSAL_REQUESTS,
                "reached": MAX_TRAVERSAL_REQUESTS,
            },
        )
        self.assertEqual(len(requests), MAX_TRAVERSAL_REQUESTS)

    def test_unsupported_codes_are_refused_before_upstream(self):
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        requests = []

        def opened(request, _timeout):
            requests.append(request.full_url)
            return FakeResponse(
                json.dumps(
                    concept("placeholder", terminology="other", version="v1", active=True)
                ).encode()
            )

        with patch("nci_sip_mcp.http_client._open", side_effect=opened):
            for case, code in enumerate(("", ".", ".."), start=1):
                requests.clear()
                with self.subTest(case=case):
                    failed, result = self.call(
                        "get_concept", terminology="other", release="v1", code=code
                    )
                    self.assertEqual(requests, [])
                    self.assertTrue(failed)
                    self.assertEqual(result["error"]["code"], "invalid_request")
                    self.assertEqual(result["error"]["details"]["parameter"], "code")

    def test_supported_codes_reach_one_concept_request(self):
        code = "opaque/part?label#value"
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        response = FakeResponse(
            json.dumps(concept(code, terminology="other", version="v1", active=True)).encode()
        )
        with patch("nci_sip_mcp.http_client._open", return_value=response) as opened:
            failed, result = self.call("get_concept", terminology="other", release="v1", code=code)
        self.assertFalse(failed)
        self.assertEqual(result["code"], code)
        self.assertEqual(
            [row.args[0].full_url for row in opened.call_args_list],
            [
                "https://example.invalid/api/v1/concept/other_v1/"
                "opaque%2Fpart%3Flabel%23value?include=minimal"
            ],
        )

    def test_relation_failures_keep_returned_values_as_data(self):
        returned_text = "untrusted upstream value"
        original = self.evs.concepts["C3262"]["children"]
        self.evs.concepts["C3262"]["children"] = [{"code": returned_text, "name": "Returned name"}]
        failed, result = self.call(
            "get_concept_neighborhood", code="C3262", depth=2, kinds=["child"]
        )
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "upstream_unavailable")
        self.assertNotIn(returned_text, result["error"]["message"])

        self.evs.concepts["C3262"]["children"] = original
        failed, result = self.call(
            "get_concept_neighborhood", code="C3262", depth=2, kinds=["child"]
        )
        self.assertFalse(failed)
        self.assertEqual({row["code"] for row in result["nodes"]}, {"C3262", "C4741"})
