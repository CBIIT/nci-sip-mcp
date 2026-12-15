"""Real MCP and CLI integration of the caDSR registry tools."""

import asyncio
import base64
import gzip
import hashlib
import io
import json
import logging
import re
import sys
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

import yaml
from pydantic import TypeAdapter

from fakes import (
    FakeResponse,
    cde_response,
    cde_row,
    code_map,
    data_element,
    form,
    vm_response,
    vm_row,
)
from nci_sip_mcp import results
from nci_sip_mcp.cadsr import CaDSRClient
from nci_sip_mcp.cli import build_parser, main
from nci_sip_mcp.context import Context
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.release import RegistryState, registry_state
from test_server import ServerFixture


@patch("nci_sip_mcp.server.configure_logging")
class CaDSRProtocolTest(ServerFixture):
    def test_retired_registry_release_argument_is_invalid_before_any_upstream_call(self, _):
        with patch("nci_sip_mcp.http_client._open", return_value=FakeResponse(b"{}")) as upstream:
            result = self.session(
                lambda client: client.call_tool(
                    "get_data_element", {"publicId": "123", "registryRelease": "2026.07.01"}
                )
            )

        self.assertTrue(result.is_error, result.structured_content)
        error = result.structured_content["error"]
        self.assertEqual(error["code"], "invalid_request")
        self.assertEqual(error["details"]["parameter"], "registryRelease")
        upstream.assert_not_called()

    def test_registry_export_state_reads_only_the_export_folder(self, _):
        listing = b"<a href='releasedCDEsXML-OD.zip'>releasedCDEsXML-OD.zip</a> 2026-07-01 22:19"
        expected_uri = self.settings.cadsr_ftp_url.rstrip("/") + "/CDE/XML/"

        def replay(request, _timeout):
            if request.get_method() == "GET" and request.full_url == expected_uri:
                return FakeResponse(listing, {"Content-Type": "text/html"})
            raise HTTPError(request.full_url, 404, "Not Found", Message(), io.BytesIO(b"unknown"))

        with patch("nci_sip_mcp.http_client._open", side_effect=replay):
            result = self.session(lambda client: client.call_tool("resolve_registry_release", {}))

        self.assertFalse(result.is_error, result.structured_content)
        self.assertEqual(
            result.structured_content,
            {
                "published": False,
                "generatedAt": "2026-07-01T22:19",
                "sourceDistribution": "releasedCDEsXML-OD.zip",
            },
        )
        self.assertEqual((result.meta["ttlMs"], result.meta["cacheScope"]), (0, "public"))

    def test_list_contexts_uses_v1_for_the_request_and_provenance_on_both_origins(self, _):
        recording = Path(__file__).parent / "fixtures/cadsr/staging-context-names-2026-12-10.json"
        cases = (
            ("https://cadsrapi-stage.cancer.gov/rad", recording.read_bytes()),
            ("https://cadsrapi.cancer.gov/rad", b'{"contextNames":["TEST"]}'),
        )
        for base_url, payload in cases:
            with self.subTest(origin=base_url):
                self.settings = replace(self.settings, cadsr_base_url=base_url)
                self.context.cadsr = CaDSRClient(self.settings, user_agent="offline-test")
                expected_uri = f"{base_url}/NCILovAPI/1.0/api/v1/context_names"

                def replay(request, _timeout, expected_uri=expected_uri, payload=payload):
                    if request.get_method() == "GET" and request.full_url == expected_uri:
                        return FakeResponse(payload, {"Content-Type": "application/json"})
                    raise HTTPError(request.full_url, 404, "Not Found", Message(), io.BytesIO())

                with patch("nci_sip_mcp.http_client._open", side_effect=replay):
                    result = self.session(lambda client: client.call_tool("list_contexts", {}))

                self.assertFalse(result.is_error, result.structured_content)
                contexts = result.structured_content["contexts"]
                self.assertEqual(
                    [(row["name"], row["provenance"]["sourceUri"]) for row in contexts],
                    [(name, expected_uri) for name in json.loads(payload)["contextNames"]],
                )

    def test_list_contexts_resumes_a_cursor_issued_before_the_route_change(self, _):
        # A v1 cursor issued at 6360405 after Alpha, from the ordered list Alpha, Beta.
        previous_cursor = (
            "eyJ2IjoxLCJvZmZzZXQiOjEsImFyZ3VtZW50c0hhc2giOiIyMjgwOGEwYmRhOTZiNDYyN2VjYTdmZWZlODY0Zj"
            "BlNzYyNWQxMWIzYTViM2NkZDAwOTdmN2IzNTAzMmVlYWYxIiwiZmluZ2VycHJpbnQiOiI2NThlNjg1ZDU3YjVm"
            "YTA0ZmQ1ZGE4ODJkZWQ2NjFlZGE0MTNjMzMyYjlhMDdkMThjMTZmZTQ4NDZiNzhkNjljIn0="
        )
        with patch.object(self.context.cadsr, "list_contexts", return_value=["Alpha", "Beta"]):
            result = self.session(
                lambda client: client.call_tool(
                    "list_contexts", {"limit": 1, "cursor": previous_cursor}
                )
            )

        self.assertFalse(result.is_error, result.structured_content)
        self.assertEqual([row["name"] for row in result.structured_content["contexts"]], ["Beta"])
        self.assertNotIn("nextCursor", result.structured_content)

    def test_list_contexts_reports_an_unavailable_upstream_for_a_top_level_array(self, _):
        response = FakeResponse(b'["contextNames"]', {"Content-Type": "application/json"})
        with patch("nci_sip_mcp.http_client._open", return_value=response):
            result = self.session(lambda client: client.call_tool("list_contexts", {}))

        self.assertTrue(result.is_error, result.structured_content)
        self.assertIsInstance(result.structured_content, dict, result.content)
        self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
        self.assertNotIn("contexts", result.structured_content)

    def test_list_contexts_defaults_to_a_page_of_100_with_a_continuation(self, _):
        names = [f"Context {index:03d}" for index in range(101)]
        payload = json.dumps({"contextNames": names}).encode()

        async def paginate(client):
            first = await client.call_tool("list_contexts", {})
            self.assertFalse(first.is_error, first.structured_content)
            first_page = first.structured_content
            first_names = [row["name"] for row in first_page["contexts"]]
            self.assertEqual(len(first_names), 100)

            second = await client.call_tool("list_contexts", {"cursor": first_page["nextCursor"]})
            self.assertFalse(second.is_error, second.structured_content)
            second_page = second.structured_content
            self.assertEqual(first_names + [row["name"] for row in second_page["contexts"]], names)
            self.assertNotIn("nextCursor", second_page)

        with patch(
            "nci_sip_mcp.http_client._open",
            side_effect=lambda *_: FakeResponse(payload, {"Content-Type": "application/json"}),
        ):
            self.session(paginate)

    def test_list_contexts_withholds_retry_guidance_that_echoes_credentials(self, _):
        self.assert_retry_guidance_excludes_credentials("list_contexts")

    def test_match_value_meanings_withholds_retry_guidance_that_echoes_credentials(self, _):
        self.assert_retry_guidance_excludes_credentials("match_value_meanings", values=["White"])

    def assert_retry_guidance_excludes_credentials(self, tool: str, **arguments: list[str]) -> None:
        echoed_digits = "87654321"
        decimal_credential = f"fixture:{echoed_digits}"
        # Decode a synthetic printable UTF-8 credential whose bare Base64 is valid delta-seconds.
        decimal_token = "0406" + "4420" * 8
        token_credential = base64.b64decode(decimal_token).decode()
        withheld = {"withheld": ["retryAfter"]}
        for header_kind, credential, retry_after, guidance in (
            ("password", decimal_credential, echoed_digits, withheld),
            ("bare Base64", token_credential, decimal_token, withheld),
            ("full Basic", token_credential, f"Basic {decimal_token}", withheld),
            ("genuine", decimal_credential, "87654322", {"retryAfter": "87654322"}),
        ):
            with self.subTest(header=header_kind):
                self.settings = replace(self.settings, cadsr_credential=credential)
                cadsr = CaDSRClient(self.settings, user_agent="offline-test")
                cadsr.http.sleep = cadsr.match_http.sleep = lambda _: None
                self.context.cadsr = cadsr
                headers = Message()
                headers["Retry-After"] = retry_after

                def reject(request, _timeout, headers=headers):
                    raise HTTPError(
                        request.full_url, 429, "Too Many Requests", headers, io.BytesIO()
                    )

                with patch("nci_sip_mcp.http_client._open", side_effect=reject):
                    result = self.session(lambda client: client.call_tool(tool, arguments))

                self.assertTrue(result.is_error, result.structured_content)
                error = result.structured_content["error"]
                self.assertEqual(error["code"], "upstream_unavailable")
                details = error["details"]
                self.assertEqual(details["status"], 429)
                self.assertEqual(
                    {key: details[key] for key in details.keys() & {"retryAfter", "withheld"}},
                    guidance,
                )
                if header_kind != "genuine":
                    self.assertNotIn(retry_after, json.dumps(error))

    def test_captured_successful_vm_match_preserves_matches_beside_an_omitted_zero_group(self, _):
        # Given the complete authorized MAP-02 response, the MCP caller receives every
        # actual match; Martian's explicit string-zero omission is not a platform error.
        evidence = (
            Path(__file__).resolve().parents[1]
            / "docs/evidence/cadsr-vmmatch-2026-12-07/server-form"
        )
        body = gzip.decompress((evidence / "response.bin.gz").read_bytes())
        metadata = json.loads((evidence / "capture.json").read_bytes())
        self.assertEqual(hashlib.sha256(body).hexdigest(), metadata["response"]["bodySha256"])
        response = json.loads(body)
        # Upstream group order is not request order; the unmatched Martian group goes first.
        response["matchResults"].reverse()
        expected = [
            (group["name"], match["itemId"], match["ruleDescription"])
            for group in response["matchResults"]
            for match in group.get("matches", [])
        ]
        with patch(
            "nci_sip_mcp.http_client._open",
            return_value=FakeResponse(
                json.dumps(response).encode(), {"Content-Type": "application/json; charset=UTF-8"}
            ),
        ):
            result = self.session(
                lambda client: client.call_tool(
                    "match_value_meanings",
                    {"values": ["White", "caucasian", "other", "Martian"]},
                    meta={"correlationId": "map02-captured-200"},
                )
            )
        self.assertFalse(result.is_error, result.structured_content)
        self.assertEqual(len(result.structured_content["matches"]), 73)
        self.assertNotIn("error", result.structured_content)
        self.assertEqual(
            [
                (match.get("value"), match["item"]["publicId"], match["rule"])
                for match in result.structured_content["matches"]
            ],
            expected,
        )

    def test_recorded_vm_matches_name_the_input_and_publish_it_as_a_required_string(self, _):
        recorded = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "acceptance/fixtures/recorded/cadsr/vm-match-male.json"
            ).read_bytes()
        )

        async def exchange(client):
            return await client.list_tools(), await client.call_tool(
                "match_value_meanings", {"values": ["Male"]}
            )

        with patch(
            "nci_sip_mcp.http_client._open",
            return_value=FakeResponse(json.dumps(recorded["response"]["body"]).encode()),
        ):
            listing, result = self.session(exchange)
        self.assertFalse(result.is_error, result.structured_content)
        upstream = recorded["response"]["body"]["matchResults"][0]["matches"]
        self.assertEqual(
            [
                (match.get("value"), match["item"]["publicId"])
                for match in result.structured_content["matches"]
            ],
            [("Male", match["itemId"]) for match in upstream],
        )
        tool = next(tool for tool in listing.tools if tool.name == "match_value_meanings")
        schema = tool.output_schema["$defs"]["ValueMeaningMatch"]
        self.assertEqual(schema["properties"].get("value"), {"type": "string"})
        self.assertIn("value", schema["required"])

    def test_unidentifiable_value_groups_fail_instead_of_pairing_by_position(self, _):
        for name in (None, "other", "Male"):
            group = {"matches": [vm_row()]}
            if name is not None:
                group["name"] = name
            body = {"matchResults": [{"name": "Male", "matches": [vm_row()]}, group]}
            with (
                self.subTest(second_group_name=name),
                patch(
                    "nci_sip_mcp.http_client._open",
                    return_value=FakeResponse(json.dumps(body).encode()),
                ),
            ):
                result = self.session(
                    lambda client: client.call_tool(
                        "match_value_meanings", {"values": ["Male", "Female"]}
                    )
                )
            self.assertTrue(result.is_error)
            self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
            self.assertNotIn("matches", result.structured_content)

    def test_malformed_vm_matches_are_protocol_errors_with_an_operator_next_step(self, _):
        # This is a contract-crafted positive-count omission, not the captured MAP-02 zero.
        values = ["White", "caucasian", "other", "Martian"]
        body = {
            "matchResults": [
                {"name": "White", "numberOfMatches": "0", "matches": []},
                {"name": "caucasian", "numberOfMatches": "0", "matches": []},
                {"name": "other", "numberOfMatches": "0", "matches": []},
                {"name": "Martian", "numberOfMatches": "1"},
            ],
            "apiResponse": {"type": "S"},
        }
        with patch(
            "nci_sip_mcp.http_client._open", return_value=FakeResponse(json.dumps(body).encode())
        ):
            result = self.session(
                lambda client: client.call_tool(
                    "match_value_meanings",
                    {"values": values},
                    meta={"correlationId": "map02-offline"},
                )
            )
        self.assertTrue(result.is_error)
        self.assertEqual(
            result.structured_content,
            {
                "error": {
                    "code": "upstream_unavailable",
                    "message": (
                        "caDSR returned malformed matches. Ask the operator to check the API."
                    ),
                    "details": {"surface": "cadsr"},
                    "correlationId": "map02-offline",
                }
            },
        )

    def test_code_map_omitted_name_stays_absent_and_explicit_null_stays_null(self, _):
        # Given two upstream rows, MCP must distinguish omission from explicit null.
        omitted = code_map("123")
        del omitted["CRDC Name"]
        with patch.object(
            self.context.cadsr,
            "get_crdc_list",
            return_value=[omitted, code_map("456", **{"CRDC Name": None})],
        ):
            result = self.session(lambda client: client.call_tool("get_code_map", {}))
        self.assertFalse(result.is_error, result.content)
        first, second = result.structured_content["codeMaps"]
        self.assertNotIn("crdcName", first)
        self.assertIn("crdcName", second)
        self.assertIsNone(second["crdcName"])
        self.assertEqual([first["usedBy"], second["usedBy"]], [["CRDC", "CIP"]] * 2)

    def test_public_citation_schema_has_exact_optional_include_and_api_roles(self, _):
        listing = self.session(lambda client: client.list_tools())
        tool = next(tool for tool in listing.tools if tool.name == "get_data_element")
        self.assertEqual(
            tool.input_schema["properties"]["include"]["anyOf"][0]["items"]["enum"],
            [
                "permissibleValues",
                "valueDomain",
                "conceptAssociations",
                "alternateNames",
                "classificationSchemes",
                "referenceDocuments",
                "dataElementConcept",
            ],
        )
        definitions = tool.output_schema["$defs"]
        self.assertEqual(
            definitions["ConceptAssociation"]["properties"]["role"]["enum"],
            ["objectClass", "property", "representationTerm"],
        )
        self.assertNotIn("dateModified", definitions["DataElement"]["required"])
        form_tool = next(tool for tool in listing.tools if tool.name == "get_form")
        self.assertNotIn("dateModified", form_tool.output_schema["$defs"]["Form"]["required"])
        self.assertNotIn("dataElementConcept", definitions["DataElement"]["required"])
        self.assertEqual(
            set(definitions["DataElementConcept"]["properties"]),
            {
                "publicId",
                "version",
                "longName",
                "dateModified",
                "beginDate",
                "endDate",
                "objectClass",
                "property",
            },
        )
        self.assertEqual(
            definitions["ConceptAssociation"]["properties"]["primary"],
            {"type": "boolean"},
        )
        self.assertEqual(
            definitions["ValueMeaningConcept"]["properties"]["displayOrder"],
            {"type": "integer"},
        )

    def test_numeric_item_versions_preserve_upstream_spelling(self, _):
        # Given caDSR formats a numeric version differently, an explicit MCP read still
        # returns that item and its original version in both content and provenance.
        for tool, factory, requested, returned in (
            ("get_data_element", data_element, "4.0", "4"),
            ("get_form", form, "1", "1.0"),
            ("get_form", form, "1.0", "1.0"),
        ):
            with (
                self.subTest(tool=tool, requested=requested),
                patch.object(self.context.cadsr, tool, return_value=factory(version=returned)),
            ):
                result = self.session(
                    lambda client, tool=tool, requested=requested: client.call_tool(
                        tool, {"publicId": "123", "version": requested}
                    )
                )
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content["version"], returned)
                self.assertEqual(
                    result.structured_content["provenance"]["upstream"]["version"], returned
                )

    def test_distinct_item_versions_fail_closed_without_float_approximation(self, _):
        for requested, returned in (
            ("4", "3"),
            ("1.00000000000000000000000000001", "1.00000000000000000000000000002"),
        ):
            with (
                self.subTest(requested=requested),
                patch.object(
                    self.context.cadsr,
                    "get_data_element",
                    return_value=data_element(version=returned),
                ),
            ):
                result = self.session(
                    lambda client, requested=requested: client.call_tool(
                        "get_data_element", {"publicId": "123", "version": requested}
                    )
                )
                self.assertTrue(result.is_error)
                self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
                self.assertNotIn("publicId", result.structured_content)

    def test_cadsr_licence_text_is_preserved_or_rejected_before_mcp_serialization(self, _):
        for licence in ("", "Upstream attribution", 7, {"unexpected": "object"}):
            with (
                self.subTest(licence=licence),
                patch.object(
                    self.context.cadsr,
                    "get_data_element",
                    return_value=data_element(licenseText=licence),
                ),
            ):
                result = self.session(
                    lambda client: client.call_tool("get_data_element", {"publicId": "123"})
                )
                if isinstance(licence, str):
                    self.assertFalse(result.is_error)
                    # Empty text is no text: nothing is attributed that upstream did not say.
                    self.assertEqual(
                        result.structured_content["provenance"].get("attribution"), licence or None
                    )
                else:
                    self.assertTrue(result.is_error)
                    self.assertIsNotNone(result.structured_content)
                    self.assertEqual(
                        result.structured_content["error"]["code"], "upstream_unavailable"
                    )

    def test_real_mcp_preserves_large_integer_matching_scores(self, _):
        score = 10**400

        async def calls(client):
            return await asyncio.gather(
                client.call_tool("match_data_elements", {"entities": [{"name": "Q"}]}),
                client.call_tool("match_value_meanings", {"values": ["Q"]}),
            )

        with (
            patch.object(
                self.context.cadsr,
                "match_data_element",
                return_value=cde_response(matches=[cde_row(score=score)])["matchResults"],
            ),
            patch.object(
                self.context.cadsr,
                "match_value_meanings",
                return_value=vm_response(matches=[vm_row(score=score)])["matchResults"],
            ),
        ):
            results = self.session(calls)
        for result in results:
            with self.subTest(result=result):
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content["matches"][0]["score"], score)

    def test_form_and_crosswalk_resource_keep_governed_policy_alongside_matching(self, _):
        async def calls(client):
            return await asyncio.gather(
                client.call_tool("get_form", {"publicId": "123"}),
                client.read_resource("cadsr://crosswalk/crdc"),
                client.call_tool("get_code_map", {}),
                client.call_tool("match_data_elements", {"entities": [{"name": "Q"}]}),
            )

        with (
            patch.object(self.context.cadsr, "get_form", return_value=form()),
            patch.object(self.context.cadsr, "get_crdc_list", return_value=[code_map()]),
            patch.object(
                self.context.cadsr,
                "match_data_element",
                return_value=cde_response()["matchResults"],
            ),
        ):
            item, resource, tool, computed = self.session(calls)
        self.assertFalse(item.is_error)
        self.assertEqual(item.structured_content["modules"], form()["modules"])
        self.assertEqual((item.meta["ttlMs"], item.meta["cacheScope"]), (3_600_000, "public"))
        content = json.loads(resource.contents[0].text)
        self.assertEqual(
            content["codeMaps"][0]["dataElement"],
            tool.structured_content["codeMaps"][0]["dataElement"],
        )
        self.assertEqual((resource.ttl_ms, resource.cache_scope), (3_600_000, "public"))
        self.assertEqual((computed.meta["ttlMs"], computed.meta["cacheScope"]), (0, "private"))

    def test_permissible_value_error_is_private_and_cli_can_exclude_form_modules(self, _):
        result = self.session(
            lambda client: client.call_tool("get_permissible_value", {"permissibleValueId": "456"})
        )
        self.assertTrue(result.is_error)
        self.assertEqual(result.structured_content["error"]["code"], "capability_unavailable")
        self.assertEqual((result.meta["ttlMs"], result.meta["cacheScope"]), (0, "private"))
        args = build_parser().parse_args(["get-form", "--public-id", "123", "--no-modules"])
        self.assertFalse(args.includeModules)

    def test_matching_is_private_even_alongside_governed_content(self, _):
        async def calls(client):
            return await asyncio.gather(
                client.call_tool("match_data_elements", {"entities": [{"name": "Q"}]}),
                client.call_tool("match_value_meanings", {"values": ["Q"]}),
                client.call_tool("get_data_element", {"publicId": "123"}),
            )

        with (
            patch.object(
                self.context.cadsr,
                "match_data_element",
                return_value=cde_response(matches=[cde_row()])["matchResults"],
            ),
            patch.object(
                self.context.cadsr,
                "match_value_meanings",
                return_value=vm_response(matches=[vm_row()])["matchResults"],
            ),
            patch.object(self.context.cadsr, "get_data_element", return_value=data_element()),
        ):
            cde, vm, content = self.session(calls)
        for result in (cde, vm):
            self.assertFalse(result.is_error)
            self.assertEqual((result.meta["ttlMs"], result.meta["cacheScope"]), (0, "private"))
            self.assertNotIn("_meta", result.structured_content)
            self.assertEqual(len(result.structured_content["matches"]), 1)
        self.assertEqual((content.meta["ttlMs"], content.meta["cacheScope"]), (3_600_000, "public"))

    def test_empty_matching_is_private_and_invalid_nested_input_is_an_error(self, _):
        with patch.object(
            self.context.cadsr, "match_data_element", return_value=cde_response()["matchResults"]
        ):
            empty = self.session(
                lambda client: client.call_tool(
                    "match_data_elements", {"entities": [{"name": "Q"}]}
                )
            )
        self.assertFalse(empty.is_error)
        self.assertEqual(empty.structured_content["matches"], [])
        self.assertEqual((empty.meta["ttlMs"], empty.meta["cacheScope"]), (0, "private"))
        invalid = self.session(
            lambda client: client.call_tool(
                "match_data_elements",
                {
                    "entities": [{"name": "Q"}],
                    "filters": {"classificationScheme": {"publicId": "123"}},
                },
            )
        )
        self.assertTrue(invalid.is_error)
        self.assertEqual(invalid.structured_content["error"]["code"], "invalid_request")
        self.assertEqual(
            invalid.structured_content["error"]["details"]["parameter"],
            "filters.classificationScheme",
        )

    def test_cli_parses_matching_entity_and_scheme_objects(self, _):
        args = build_parser().parse_args(
            [
                "match-data-elements",
                '{"name":"Q"}',
                "--filters",
                '{"classificationScheme":{"publicId":"123","version":"2"}}',
            ]
        )
        self.assertEqual(args.entities, [{"name": "Q"}])
        self.assertEqual(
            args.filters, {"classificationScheme": {"publicId": "123", "version": "2"}}
        )

    def test_concurrent_calls_keep_the_actual_cache_class_in_protocol_metadata(self, _):
        state = RegistryState(None, "2026-07-01T22:19", "releasedCDEsXML-OD.zip")

        async def calls(client):
            return await asyncio.gather(
                client.call_tool("get_data_element", {"publicId": "123"}),
                client.call_tool("resolve_registry_release", {}),
                client.read_resource("cadsr://registry/release"),
                client.read_resource("cadsr://data-element/123/2"),
                client.read_resource("cadsr://data-element/123"),
            )

        with (
            patch.object(self.context.cadsr, "get_data_element", return_value=data_element()),
            patch.object(self.context.cadsr, "resolve_registry_release", return_value=state),
        ):
            item, resolution, resource, versioned, latest = self.session(calls)
        self.assertEqual([item.meta["ttlMs"], resolution.meta["ttlMs"]], [3_600_000, 0])
        self.assertEqual([resource.ttl_ms, versioned.ttl_ms], [3_600_000, 3_600_000])
        self.assertEqual(
            [item.meta["cacheScope"], resolution.meta["cacheScope"], resource.cache_scope],
            ["public"] * 3,
        )
        self.assertNotIn("_meta", item.structured_content)
        self.assertNotIn("ttlMs", item.model_dump(by_alias=True))
        self.assertEqual(
            json.loads(resource.contents[0].text)["provenance"]["source"], "cadsr_export"
        )
        self.assertEqual(json.loads(versioned.contents[0].text)["version"], "2")
        self.assertEqual(json.loads(latest.contents[0].text)["publicId"], "123")
        self.assertEqual(latest.ttl_ms, 3_600_000)

    def test_verified_pinned_tool_content_is_long_lived_and_public(self, _):
        row = {"identifier": "known", "generatedAt": "2026-07-01T22:19"}
        with (
            patch.object(self.context.cadsr, "get_registry_releases", return_value=[row]),
            patch.object(self.context.cadsr, "get_data_element", return_value=data_element()),
        ):
            result = self.session(
                lambda client: client.call_tool(
                    "get_data_element", {"publicId": "123", "registryRelease": "known"}
                )
            )
        self.assertFalse(result.is_error)
        self.assertEqual((result.meta["ttlMs"], result.meta["cacheScope"]), (86_400_000, "public"))
        self.assertEqual(result.structured_content["provenance"]["release"]["identifier"], "known")

    def test_registry_resource_names_only_a_published_release_in_its_provenance(self, _):
        for identifier in (None, "known"):
            state = RegistryState(identifier, "2026-07-01T22:19", "distribution")
            with (
                self.subTest(identifier=identifier),
                patch.object(self.context.cadsr, "resolve_registry_release", return_value=state),
            ):
                resource = self.session(
                    lambda client: client.read_resource("cadsr://registry/release")
                )
                result = json.loads(resource.contents[0].text)
                expected = {"registry": "cadsr"}
                if identifier is not None:
                    expected |= {"identifier": identifier, "date": state.generated_at}
                self.assertEqual(result["provenance"]["release"], expected)
                self.assertEqual(result["published"], identifier is not None)
                self.assertEqual(resource.ttl_ms, 3_600_000)

    def test_invalid_and_unavailable_calls_are_uncached_private_protocol_errors(self, _):
        for tool, arguments, code in (
            ("get_data_element", {"publicId": 123}, "invalid_request"),
            ("list_classification_schemes", {"context": "TEST"}, "capability_unavailable"),
            ("search_data_elements", {"query": "Q", "filters": {"other": "x"}}, "invalid_request"),
        ):
            with self.subTest(tool=tool):
                result = self.session(
                    lambda client, tool=tool, arguments=arguments: client.call_tool(tool, arguments)
                )
                self.assertTrue(result.is_error)
                self.assertEqual(result.structured_content["error"]["code"], code)
                self.assertEqual((result.meta["ttlMs"], result.meta["cacheScope"]), (0, "private"))

    def test_cli_uses_kebab_flags_and_parses_filter_objects(self, _):
        parser = build_parser()
        args = parser.parse_args(
            ["get-data-element", "--public-id", "123", "--registry-release", "known"]
        )
        self.assertEqual((args.publicId, args.registryRelease), ("123", "known"))
        search = parser.parse_args(["search-data-elements", "Q", "--filters", '{"context":"TEST"}'])
        self.assertEqual(search.filters, {"context": "TEST"})


def list_cases():
    return (
        ("list_contexts", "list_contexts", {}, "contexts", ["Alpha", "Beta", "Gamma"]),
        (
            "search_data_elements",
            "search_data_elements",
            {"query": "Q"},
            "results",
            [data_element(str(identifier)) for identifier in (101, 102, 103)],
        ),
        (
            "get_code_map",
            "get_crdc_list",
            {},
            "codeMaps",
            [code_map(str(identifier)) for identifier in (101, 102, 103)],
        ),
    )


def upstream_list(operation, rows):
    return {"DataElements": rows} if operation == "search_data_elements" else rows


def old_cursor(operation):
    arguments = {"tool": operation, "limit": 1, "registryRelease": None}
    if operation == "search_data_elements":
        arguments |= {"query": "Q", "mode": "lexical", "filters": {}}
    if operation == "get_code_map":
        arguments |= {"sourceSystem": "CRDC", "targetContext": None, "dataElementId": None}
    record = {"v": 1, "arguments": arguments, "offset": 1}
    return base64.urlsafe_b64encode(json.dumps(record).encode()).decode()


@patch("nci_sip_mcp.server.configure_logging")
class CaDSRListCursorTest(ServerFixture):
    def test_search_resumes_a_prior_v1_cursor_with_unicode_and_fractional_version(self, _):
        # Issued at 7d67777b for the query café after item 101 (version 0.5).
        previous_cursor = (
            "eyJ2IjoxLCJvZmZzZXQiOjEsImFyZ3VtZW50c0hhc2giOiIwZTg5MmFlOTg3MTcyZGRhNmNkNzIwMmNmNTcw"
            "ODBiZTZhOTM5NGQ0OTUxMDJhOGViYWU3ODI5OGMzYzQ4NDc4IiwiZmluZ2VycHJpbnQiOiI2NzBiMjNlZWRk"
            "MDliYjliN2NkOWExZGFjZmE0NmE2Y2RjNGZiMWVlMmU1OWRmZDNkNmU1YjY0MjQzYzZkNzA0In0="
        )
        rows = [data_element("101", version="0.5"), data_element("102")]
        with patch.object(
            self.context.cadsr, "search_data_elements", return_value={"DataElements": rows}
        ):
            result = self.session(
                lambda client: client.call_tool(
                    "search_data_elements", {"query": "café", "limit": 1, "cursor": previous_cursor}
                )
            )
        self.assertFalse(result.is_error, result.structured_content)
        self.assertEqual(
            [row["dataElement"]["publicId"] for row in result.structured_content["results"]],
            ["102"],
        )
        self.assertNotIn("nextCursor", result.structured_content)

    def two_pages(self, operation, method, arguments, before, after):
        async def calls(client):
            first = await client.call_tool(
                operation, arguments | {"limit": 1}, meta={"correlationId": "page-one"}
            )
            self.assertFalse(first.is_error, first.content)
            second = await client.call_tool(
                operation,
                arguments | {"limit": 1, "cursor": first.structured_content["nextCursor"]},
                meta={"correlationId": "page-two"},
            )
            return first, second

        with patch.object(
            self.context.cadsr,
            method,
            side_effect=[upstream_list(operation, before), upstream_list(operation, after)],
        ):
            return self.session(calls)

    def test_changed_list_is_refused_even_when_the_next_offset_still_exists(self, _):
        # Given page one, changing the full applied list must not silently skip or repeat items.
        for operation, method, arguments, key, rows in list_cases():
            added = (
                "Delta"
                if key == "contexts"
                else (data_element("104") if key == "results" else code_map("104"))
            )
            changes = {
                "reordered": [rows[1], rows[0], rows[2]],
                "lengthened": [*rows, added],
                "shortened": rows[:-1],
                "replaced unread identity": [rows[0], rows[1], added],
            }
            if key != "contexts":
                changed_version = deepcopy(rows)
                changed_version[2]["version" if key == "results" else "Version"] = (
                    "2.00000000000000000000000000001"
                )
                changes["changed unread version"] = changed_version
            for change, after in changes.items():
                with self.subTest(operation=operation, change=change):
                    _, second = self.two_pages(operation, method, arguments, rows, after)
                    self.assertTrue(second.is_error, second.content)
                    error = second.structured_content["error"]
                    self.assertEqual(error["code"], "invalid_request")
                    self.assertEqual(error["details"]["parameter"], "cursor")
                    self.assertIn("Restart", error["message"])
                    self.assertNotIn(key, second.structured_content)
                    self.assertNotIn("nextCursor", second.structured_content)

    def test_unchanged_lists_continue_in_order_without_repeats(self, _):
        for operation, method, arguments, key, rows in list_cases():
            with self.subTest(operation=operation):

                async def calls(client, operation=operation, arguments=arguments, rows=rows):
                    pages = []
                    applied = arguments | {"limit": 1}
                    for _ in rows:
                        result = await client.call_tool(operation, applied)
                        self.assertFalse(result.is_error, result.content)
                        pages.append(result.structured_content)
                        applied |= {"cursor": result.structured_content.get("nextCursor")}
                    return pages

                with patch.object(
                    self.context.cadsr, method, return_value=upstream_list(operation, rows)
                ):
                    pages = self.session(calls)
                self.assertEqual([len(page[key]) for page in pages], [1, 1, 1])
                items = [page[key][0] for page in pages]
                if key == "contexts":
                    self.assertEqual([item["name"] for item in items], ["Alpha", "Beta", "Gamma"])
                else:
                    self.assertEqual(
                        [item["dataElement"]["publicId"] for item in items], ["101", "102", "103"]
                    )
                self.assertNotIn("nextCursor", pages[-1])

    def test_item_text_edits_are_served_with_each_pages_own_provenance(self, _):
        # Given stable identities/order, page two must serve its current text, not a snapshot.
        for operation, method, arguments, key, rows in list_cases()[1:]:
            with self.subTest(operation=operation):
                after = deepcopy(rows)
                text_key = "longName" if key == "results" else "CRDC Name"
                after[1][text_key] = "Edited text"
                first, second = self.two_pages(operation, method, arguments, rows, after)
                self.assertFalse(second.is_error, second.content)
                record = second.structured_content[key][0]
                item = record["dataElement"] if key == "results" else record
                self.assertEqual(
                    item["longName" if key == "results" else "crdcName"], "Edited text"
                )
                self.assertEqual(record["dataElement"]["publicId"], "102")
                first_item = first.structured_content[key][0]
                first_provenance = (first_item["dataElement"] if key == "results" else first_item)[
                    "provenance"
                ]
                provenance = item["provenance"]
                self.assertEqual(first_provenance["correlationId"], "page-one")
                self.assertEqual(provenance["correlationId"], "page-two")

    def test_numeric_version_spelling_is_not_a_new_item_identity(self, _):
        for operation, method, arguments, key, rows in list_cases()[1:]:
            for spelling in ("2.0", "0002.000"):
                with self.subTest(operation=operation, spelling=spelling):
                    after = deepcopy(rows)
                    after[1]["version" if key == "results" else "Version"] = spelling
                    _, second = self.two_pages(operation, method, arguments, rows, after)
                    self.assertFalse(second.is_error, second.content)
                    self.assertEqual(
                        second.structured_content[key][0]["dataElement"]["version"], spelling
                    )

    def test_whole_numeric_version_change_in_an_unread_item_refuses_continuation(self, _):
        # Given page one, 1.0 -> 2.0 in an unread item must not silently keep its identity.
        for operation, method, arguments, key, rows in list_cases()[1:]:
            with self.subTest(operation=operation):
                before = deepcopy(rows)
                after = deepcopy(rows)
                version_key = "version" if key == "results" else "Version"
                before[2][version_key], after[2][version_key] = "1.0", "2.0"
                _, second = self.two_pages(operation, method, arguments, before, after)
                self.assertTrue(second.is_error, second.content)
                error = second.structured_content["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertEqual(error["details"]["parameter"], "cursor")
                self.assertIn("The list changed between pages. Restart", error["message"])
                self.assertNotIn(key, second.structured_content)

    def test_malformed_list_fingerprint_requires_restart_before_an_upstream_read(self, _):
        # Given a valid first page, malformed digest text is a local token failure,
        # not a changed upstream list and not permission for a second protected read.
        for malformed in ("", "z" * 64, "a" * 63, "a" * 65):
            with self.subTest(fingerprint=malformed):

                async def calls(client, malformed=malformed):
                    first = await client.call_tool("list_contexts", {"limit": 1})
                    self.assertFalse(first.is_error, first.content)
                    token = first.structured_content["nextCursor"]
                    payload = json.loads(base64.urlsafe_b64decode(token))
                    payload["fingerprint"] = malformed
                    damaged = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
                    return await client.call_tool("list_contexts", {"limit": 1, "cursor": damaged})

                with patch.object(
                    self.context.cadsr, "list_contexts", return_value=["Alpha", "Beta"]
                ) as upstream:
                    result = self.session(calls)
                self.assertTrue(result.is_error, result.content)
                error = result.structured_content["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertEqual(error["details"]["parameter"], "cursor")
                self.assertIn("no valid list fingerprint. Restart", error["message"])
                self.assertEqual(upstream.call_count, 1)
                self.assertNotIn("contexts", result.structured_content)

    def test_pre_fingerprint_cursors_require_one_restart(self, _):
        # Given a v1 pre-change token, refuse it rather than guessing which list it continued.
        for operation, method, arguments, key, rows in list_cases():
            with self.subTest(operation=operation):
                with patch.object(
                    self.context.cadsr, method, return_value=upstream_list(operation, rows)
                ):
                    result = self.session(
                        lambda client, operation=operation, arguments=arguments: client.call_tool(
                            operation, arguments | {"limit": 1, "cursor": old_cursor(operation)}
                        )
                    )
                self.assertTrue(result.is_error, result.content)
                self.assertEqual(result.structured_content["error"]["code"], "invalid_request")
                self.assertEqual(
                    result.structured_content["error"]["details"]["parameter"], "cursor"
                )
                self.assertIn("Restart", result.structured_content["error"]["message"])
                self.assertNotIn(key, result.structured_content)


class CaDSRCursorCapacityTest(ServerFixture):
    def test_an_accepted_long_target_context_keeps_a_usable_continuation(self):
        # This selector fit the old token ceiling; a fingerprint must not break its next page.
        target = "A" * 5920

        async def calls(client):
            arguments = {"targetContext": target, "limit": 1}
            first = await client.call_tool("get_code_map", arguments)
            self.assertFalse(first.is_error, first.content)
            return await client.call_tool(
                "get_code_map", arguments | {"cursor": first.structured_content["nextCursor"]}
            )

        with patch.object(
            self.context.cadsr,
            "get_crdc_list",
            return_value=[
                code_map("101", **{"Used By": target}),
                code_map("102", **{"Used By": target}),
            ],
        ):
            result = self.session(calls)
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(result.structured_content["codeMaps"][0]["dataElement"]["publicId"], "102")
        self.assertNotIn("nextCursor", result.structured_content)


ROOT = Path(__file__).resolve().parents[1]
RECORDS = yaml.safe_load((ROOT / "spec/records.yaml").read_text())
TOOLS = yaml.safe_load((ROOT / "spec/tools.yaml").read_text())
RECORD_TYPES = {
    "cited_item": results.CitedItem,
    "data_element_concept": results.DataElementConcept,
    "registry_release": results.RegistryReleaseResult,
    "data_element": results.DataElement,
    "permissible_value": results.PermissibleValue,
    "classification_scheme": results.ClassificationScheme,
    "context": results.RegistryContext,
    "data_element_match": results.DataElementMatch,
    "value_meaning_match": results.ValueMeaningMatch,
    "form": results.Form,
    "code_map": results.CodeMap,
}


def schema(record):
    return TypeAdapter(record).json_schema()


def fields_in(text, occurrence=0):
    declaration = re.findall(r"\{([^{}]*)\}", text)[occurrence]
    return {
        part.strip().removesuffix("[]").removesuffix("?"): "?" not in part
        for part in declaration.split(",")
    }


class CaDSRAdapterBoundaryTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch(
                "nci_sip_mcp.http_client._open",
                side_effect=AssertionError("Unexpected HTTP request"),
            )
        )

    def injected_context(self):
        self.state = registry_state(
            "1901-02-03T04:05", None, source_distribution="releasedCDEsXML-OD.zip"
        )
        client = SimpleNamespace(resolve_registry_release=lambda: self.state)
        return Context(
            self.settings,
            cadsr=client,
            evs=self.evs,
            index=self.context.index,
            embedding_provider=self.context.embedding_provider,
        )

    def test_injected_cadsr_produces_the_result_without_a_release_selection_audit(self):
        context = self.injected_context()
        logging.disable(logging.NOTSET)
        with self.assertLogs("nci_sip_mcp.audit", level="INFO") as captured:
            result = invoke(context, "resolve_registry_release")
        self.assertEqual(result, self.state.to_dict())
        self.assertNotIn("selection", captured.records[-1].structured.get("release", {}))

    def test_registry_resolution_cli_command_returns_the_injected_content_state(self):
        self.assertIn("resolve-registry-release", build_parser().format_help())
        context = self.injected_context()
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["nci-sip-mcp", "resolve-registry-release"]),
            patch("nci_sip_mcp.cli.Context", return_value=context),
            patch("nci_sip_mcp.cli.configure_logging"),
            redirect_stdout(output),
        ):
            status = main()
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue()), self.state.to_dict())

    def test_real_mcp_names_invalid_arguments_without_echoing_submitted_values(self):
        submitted_value = "example-private-input"

        async def interact(client):
            results = []
            for operation, arguments in (
                ("get_concept", {"terminology": "ncit"}),
                ("match_data_elements", {"entities": [{}]}),
                ("match_data_elements", {"entities": [{"name": {"text": submitted_value}}]}),
            ):
                result = await client.call_tool(operation, arguments)
                self.assertNotIn(submitted_value, result.model_dump_json())
                results.append(result.structured_content["error"])
            return results

        errors = self.session(interact)
        self.assertEqual([error["code"] for error in errors], ["invalid_request"] * 3)
        self.assertEqual(
            [error.get("details", {}).get("parameter") for error in errors],
            ["code", "entities.0", "entities"],
        )
        self.assertEqual(self.evs.calls, [])


class CaDSRRecordSchemaTest(TestCase):
    def assert_fields(self, record, fields):
        actual = schema(record)
        self.assertEqual(set(actual["properties"]), set(fields))
        self.assertEqual(
            set(actual.get("required", [])), {key for key, required in fields.items() if required}
        )

    def test_all_cadsr_record_keys_and_optionality_match_specification(self):
        for name, record in RECORD_TYPES.items():
            with self.subTest(record=name):
                fields = {
                    key: not field.get("optional", False)
                    for key, field in RECORDS[name]["fields"].items()
                }
                if name == "registry_release":
                    # The same record is a tool result and a resource; M3.2 adds
                    # top-level provenance only for its resource representation.
                    fields["provenance"] = False
                self.assert_fields(record, fields)

    def test_nested_record_fields_match_the_specification_declarations(self):
        pv = RECORDS["permissible_value"]["fields"]["valueMeaning"]["content"]
        cases = (
            (results.ValueMeaning, pv, 0),
            (results.ValueMeaningConcept, pv, 1),
            (
                results.CitedItem,
                RECORDS["classification_scheme"]["fields"]["items"]["content"],
                0,
            ),
            (
                results.ConceptAssociation,
                RECORDS["data_element"]["fields"]["conceptAssociations"]["content"],
                0,
            ),
            (
                results.MatchedRegistryItem,
                RECORDS["value_meaning_match"]["fields"]["item"]["content"],
                0,
            ),
            (
                results.MatchCrosswalk,
                RECORDS["value_meaning_match"]["fields"]["crosswalk"]["content"],
                0,
            ),
            (results.CodeMapIdentity, RECORDS["code_map"]["fields"]["dataElement"]["content"], 0),
            (results.CodeMapValue, RECORDS["code_map"]["fields"]["values"]["content"], 0),
            (
                results.RegistryReference,
                RECORDS["provenance"]["fields"]["release"]["forms"]["registry"],
                0,
            ),
            (results.DataElementHit, TOOLS["search_data_elements"]["returns"], 0),
        )
        for record, text, occurrence in cases:
            with self.subTest(record=record.__name__):
                self.assert_fields(record, fields_in(text, occurrence))

    def test_search_envelope_matches_the_tool_contract_and_empty_page_provenance(self):
        declared = TOOLS["search_data_elements"]["returns"]
        outer = re.sub(r"\[\{[^{}]*\}\]", "[]", declared)
        self.assert_fields(results.DataElementSearch, fields_in(outer) | {"provenance": False})

    def test_nested_closed_value_sets_remain_closed(self):
        declarations = (
            (results.RegistryReference, "registry", ["cadsr"], "provenance", "release"),
            (
                results.MatchedRegistryItem,
                "itemType",
                ["Concept", "ValueMeaning"],
                "value_meaning_match",
                "item",
            ),
            (
                results.ConceptAssociation,
                "role",
                ["objectClass", "property", "representationTerm"],
                "data_element",
                "conceptAssociations",
            ),
        )
        for record, field, values, name, specification_field in declarations:
            with self.subTest(record=record.__name__, field=field):
                text = str(RECORDS[name]["fields"][specification_field])
                self.assertTrue(all(value in text for value in values))
                declaration = schema(record)["properties"][field]
                actual = declaration.get("enum", [declaration.get("const")])
                self.assertEqual(set(actual), set(values))

    def test_every_cadsr_field_preserves_its_nullability_contract(self):
        # caDSR's own nullable text metadata passes through unchanged (A9.1); a registry item's
        # name and statuses never do (#295). vmMatch's optional metadata is instead absent on
        # null, per its record.
        item_text = {"context", "dateCreated", "dateModified"}
        nullable = {
            results.DataElement: item_text
            | {
                "definition",
                "shortName",
                "latestVersionIndicator",
                "beginDate",
                "endDate",
                "origin",
            },
            results.Form: item_text | {"definition", "type", "beginDate", "endDate"},
            results.RegistryItemIdentity: set(),
            results.ValueMeaning: {"dateModified", "beginDate", "endDate"},
            results.CitedItem: {"dateModified", "beginDate", "endDate"},
            results.DataElementConcept: {"dateModified", "beginDate", "endDate"},
            results.PermissibleValue: {"dateModified", "beginDate", "endDate"},
            results.ValueMeaningConcept: {"longName", "terminology"},
            results.ConceptAssociation: {"longName", "terminology"},
            results.ClassificationScheme: {"dateModified", "beginDate", "endDate"},
            results.CodeMap: {"crdcName"},
        }
        nested = {
            results.MatchedRegistryItem,
            results.MatchCrosswalk,
            results.CodeMapIdentity,
            results.CodeMapValue,
            results.RegistryReference,
            results.DataElementHit,
            results.DataElementSearch,
        }
        for record in set(RECORD_TYPES.values()) | set(nullable) | nested:
            for field, declaration in schema(record)["properties"].items():
                with self.subTest(record=record.__name__, field=field):
                    permits_null = {"type": "null"} in declaration.get("anyOf", [])
                    self.assertEqual(permits_null, field in nullable.get(record, set()))
