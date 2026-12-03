"""Caller-facing input and error contracts exercised through the MCP server."""

import base64
import io
import json
from dataclasses import replace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit

from fakes import FakeResponse, concept, data_element, terminology_row
from nci_sip_mcp.bounds import MAX_TRAVERSAL_REQUESTS
from nci_sip_mcp.cadsr import CaDSRClient
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.traffic_identity import product_user_agent
from test_search_paging import reposition
from test_server import ServerFixture


class InputContractTest(ServerFixture):
    def test_release_errors_keep_only_verifiable_details(self):
        key = "synthetic-licence-key"
        self.settings = replace(self.settings, evs_license_key=key)
        self.context.settings = self.settings
        self.context.evs = EVSClient(
            "https://example.invalid",
            license_key=key,
            max_attempts=1,
            user_agent=product_user_agent(),
        )
        for case, version in enumerate(
            (None, "untrusted upstream value", key, {"item": "value"}), 1
        ):
            with self.subTest(case=case):
                response = FakeResponse(
                    json.dumps(concept("C3262", version=version, active=True)).encode()
                )
                with patch("nci_sip_mcp.http_client._open", return_value=response):
                    failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                error = result["error"]
                self.assertEqual(error["code"], "release_mismatch")
                self.assertNotIn("served", error["details"])
                self.assertIn("unavailable", error["message"])
                self.assertIn("resolve_release", error["message"])
                self.assertIn(
                    "current release, not the release of the failed response", error["message"]
                )
                self.assertNotIn(key, json.dumps(result))
        response = FakeResponse(
            json.dumps(concept("C3262", version="26.07a", active=True)).encode()
        )
        with patch("nci_sip_mcp.http_client._open", return_value=response):
            failed, result = self.call("get_concept", code="C3262")
        self.assertTrue(failed)
        self.assertEqual(result["error"]["details"]["served"], ["26.07a"])
        listing = json.dumps([terminology_row(version="26.08d")]).encode()
        with patch(
            "nci_sip_mcp.http_client._open",
            side_effect=[FakeResponse(listing), FakeResponse(listing)],
        ):
            failed, current = self.call("resolve_release", terminology="ncit")
        self.assertFalse(failed)
        self.assertEqual(current["version"], "26.08d")

    def test_registry_errors_name_a_current_state_lookup(self):
        self.settings = replace(self.settings, cadsr_base_url="https://example.invalid")
        self.context.settings = self.settings
        self.context.cadsr = CaDSRClient(self.settings, user_agent=product_user_agent())
        listing = {
            "registryReleases": [
                {"identifier": "R1", "generatedAt": "2026-07-01T22:19", "latest": True}
            ]
        }
        responses = [
            FakeResponse(json.dumps(listing).encode()),
            FakeResponse(
                json.dumps({"DataElement": data_element(), "registryRelease": "R2"}).encode()
            ),
        ]
        with patch("nci_sip_mcp.http_client._open", side_effect=responses):
            failed, result = self.call("get_data_element", publicId="123", registryRelease="R1")
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "release_mismatch")
        self.assertNotIn("served", result["error"]["details"])
        self.assertEqual(result["error"]["details"], {"requested": "R1", "source": "cadsr"})
        self.assertIn("unavailable", result["error"]["message"])
        self.assertIn("resolve_registry_release", result["error"]["message"])
        self.assertIn(
            "current registry state, not the state of the failed response",
            result["error"]["message"],
        )
        responses = [
            FakeResponse(json.dumps(listing).encode()),
            FakeResponse(
                json.dumps({"DataElement": data_element(), "registryRelease": "R1"}).encode()
            ),
        ]
        with patch("nci_sip_mcp.http_client._open", side_effect=responses):
            failed, result = self.call("get_data_element", publicId="123", registryRelease="R1")
        self.assertFalse(failed)
        self.assertEqual(result["provenance"]["release"]["identifier"], "R1")
        response = FakeResponse(json.dumps(listing).encode())
        with patch("nci_sip_mcp.http_client._open", return_value=response):
            failed, current = self.call("resolve_registry_release")
        self.assertFalse(failed)
        self.assertEqual(current["identifier"], "R1")

    def test_retry_details_preserve_verified_server_guidance(self):
        key = "synthetic:licence/key"
        encoded = quote(key, safe="")
        encoded_credential = base64.b64encode(b"fixture:credential").decode()
        self.settings = replace(self.settings, evs_license_key=key)
        self.context.settings = self.settings
        self.context.evs = EVSClient(
            "https://example.invalid",
            license_key=key,
            max_attempts=1,
            user_agent=product_user_agent(),
        )
        values = (
            key,
            encoded,
            encoded_credential,
            "Sun, 06 Nov 1994 08:49:37 GMT " + encoded,
            "",
            "Sun, 31 Feb 1994 08:49:37 GMT",
            "\uff11\uff15",
        )
        for case, value in enumerate(values, 1):
            with self.subTest(case=case):

                def unavailable(request, _timeout, value=value):
                    raise HTTPError(
                        request.full_url,
                        503,
                        "Unavailable",
                        {"Retry-After": value},
                        io.BytesIO(b"{}"),
                    )

                with patch("nci_sip_mcp.http_client._open", side_effect=unavailable):
                    failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn("retryAfter", result["error"]["details"])
                self.assertIn("Retry timing is unavailable", result["error"]["message"])
                self.assertIn("Repeat the original call", result["error"]["message"])
                for hidden in (key, encoded, encoded_credential):
                    self.assertNotIn(hidden, json.dumps(result))
        for case, value in enumerate(
            (
                "15",
                "Sun, 06 Nov 1994 08:49:37 GMT",
                "Sunday, 06-Nov-94 08:49:37 GMT",
                "Sun Nov  6 08:49:37 1994",
            ),
            1,
        ):
            with self.subTest(valid_case=case):

                def unavailable(request, _timeout, value=value):
                    raise HTTPError(
                        request.full_url,
                        503,
                        "Unavailable",
                        {"Retry-After": value},
                        io.BytesIO(b"{}"),
                    )

                with patch("nci_sip_mcp.http_client._open", side_effect=unavailable):
                    failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                self.assertEqual(result["error"]["details"]["retryAfter"], value)
                self.assertNotIn("Retry timing is unavailable", result["error"]["message"])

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
        requested_codes = [
            code
            for method, _terminology, codes in self.evs.calls
            if method == "get_concepts_by_codes"
            for code in codes
        ]
        self.assertEqual(requested_codes, ["C3262"])
        self.assertNotIn(returned_text, result["error"]["message"])

        self.evs.concepts["C3262"]["children"] = original
        failed, result = self.call(
            "get_concept_neighborhood", code="C3262", depth=2, kinds=["child"]
        )
        self.assertFalse(failed)
        self.assertEqual({row["code"] for row in result["nodes"]}, {"C3262", "C4741"})
