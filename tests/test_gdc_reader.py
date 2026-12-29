"""Exact GDC mapping requests through registry callers and a real local HTTP server."""

import asyncio
import json
import logging
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from mcp.client import Client

from fakes import NCIT, FakeSSIS, concept, element, terminology_row
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.permissions import Authority, Principal
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.server import create_mcp
from nci_sip_mcp.traffic_identity import product_user_agent
from test_http_client import Reply, ServerTestCase

MAPSET_PATH = "/api/v1/mapset/NCIt_Maps_To_GDC"
MAPS_PATH = "/api/v1/concept/ncit_26.06e/C1/maps"
GDC_BOUND = 1000
CAPABILITIES = frozenset(
    {
        "ground_value",
        "get_concept",
        "find_data_elements_for_concept",
        "resolve_stored_value",
        "get_code_map",
    }
)


class ExactGdcReaderTest(ServerTestCase):
    def setUp(self):
        root = logging.getLogger()
        self.addCleanup(setattr, root, "handlers", root.handlers[:])
        self.addCleanup(root.setLevel, root.level)
        self.now = 1000
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(data_dir=Path(directory.name))
        self.mapset = {"code": "NCIt_Maps_To_GDC", "version": "26.06e"}
        self.maps = [
            {
                "targetTerminology": "GDC",
                "targetCode": "diagnosis",
                "targetName": " exact literal ",
                "type": "Maps_To",
                "licenseText": "mapping attribution",
            },
            {
                "targetTerminology": "ICD10",
                "targetCode": "C00",
                "targetName": "not a GDC value",
                "type": "Maps_To",
            },
        ]
        self.server = self.serve()
        # A regressed CRDC guard must reach this local server, never the live caDSR endpoint.
        self.settings = replace(
            self.settings, cadsr_base_url=self.server.url, cadsr_ftp_url=self.server.url
        )
        self.server.script = Mock()
        self.server.script.pop.side_effect = self.response
        self.evs = EVSClient(self.server.url, max_attempts=1, user_agent=product_user_agent())
        self.ssis = FakeSSIS(self.settings)
        self.ssis.elements = [element(123)]
        self.ssis.values = [
            {"id": "123", "version": "1", "value": "graph literal", "concept": NCIT + "C1"}
        ]
        self.context = Context(self.settings, evs=self.evs, ssis=self.ssis)

    def response(self, _index):
        path = urlsplit(self.server.seen[-1][0]).path
        payloads = {
            "/api/v1/metadata/terminologies": [terminology_row()],
            MAPSET_PATH: self.mapset,
            MAPS_PATH: self.maps,
            "/api/v1/concept/ncit_26.06e/C1": concept("C1", active=True),
            MAPSET_PATH + "/maps": {"total": 0, "maps": []},
        }
        if payloads.get(path) is None:
            return Reply(404, b'{"message":"Unexpected fixture path"}')
        return Reply(body=json.dumps(payloads[path]).encode())

    def call_gdc(self, operation):
        self.server.seen.clear()
        return invoke(self.context, operation, conceptCode="C1", commons="GDC", release="26.06e")

    def mapping_paths(self):
        return [
            urlsplit(path).path
            for path, _ in self.server.seen
            if "/mapset/" in path or urlsplit(path).path.endswith("/maps")
        ]

    def secured_call(self, operation, capabilities, commons="GDC"):
        self.server.seen.clear()
        self.ssis.calls.clear()

        async def resolve():
            return Authority(
                Principal("https://issuer.test", "caller"), capabilities, "policy-1", 1060
            )

        async def scenario():
            server = create_mcp(self.settings, context=self.context, authority_resolver=resolve)
            async with Client(server, cache=None) as client:
                return await client.call_tool(operation, {"conceptCode": "C1", "commons": commons})

        with patch("nci_sip_mcp.permissions.time", side_effect=lambda: self.now):
            return asyncio.run(scenario())

    def test_mcp_missing_selected_child_grants_refuse_before_any_upstream_read(self):
        # Given verified but incomplete authority, both MCP callers refuse the selected
        # stored-value route before EVS, Shared SI or caDSR can read anything.
        for commons, missing in (("GDC", "resolve_stored_value"), ("CRDC", "get_code_map")):
            for operation in ("resolve_stored_value", "ground_value"):
                with self.subTest(commons=commons, operation=operation):
                    result = self.secured_call(operation, CAPABILITIES - {missing}, commons)
                    self.assertTrue(result.is_error)
                    self.assertEqual(set(result.structured_content), {"error"})
                    self.assertEqual(
                        result.structured_content["error"]["code"], "permission_denied"
                    )
                    self.assertEqual(self.server.seen, [])
                    self.assertEqual(self.ssis.calls, [])

    def test_mcp_granted_gdc_callers_return_values_without_crosswalk_permission(self):
        for operation in ("resolve_stored_value", "ground_value"):
            with self.subTest(operation=operation):
                result = self.secured_call(operation, CAPABILITIES - {"get_code_map"})
                self.assertFalse(result.is_error)
                self.assertEqual(
                    [row["value"] for row in result.structured_content["storedValues"]],
                    [" exact literal "],
                )
                self.assertEqual(self.mapping_paths(), [MAPSET_PATH, MAPS_PATH])

    def test_mcp_expiry_after_release_read_blocks_the_gdc_mapset_read(self):
        read = self.response

        def expire(index):
            reply = read(index)
            self.now = 1061
            return reply

        self.server.script.pop.side_effect = expire
        result = self.secured_call("resolve_stored_value", CAPABILITIES)
        self.assertTrue(result.is_error)
        self.assertEqual(result.structured_content["error"]["code"], "permission_denied")
        self.assertEqual(
            [urlsplit(path).path for path, _ in self.server.seen],
            ["/api/v1/metadata/terminologies"],
        )
        self.assertEqual(self.mapping_paths(), [])

    def test_mcp_expiry_after_graph_reads_blocks_each_stored_value_route(self):
        read = self.ssis.find_permissible_values

        def expire(*args, **kwargs):
            rows = read(*args, **kwargs)
            self.now = 1061
            return rows

        for commons in ("GDC", "CRDC"):
            self.now = 1000
            with (
                self.subTest(commons=commons),
                patch.object(self.ssis, "find_permissible_values", side_effect=expire),
            ):
                result = self.secured_call("ground_value", CAPABILITIES, commons)
                self.assertTrue(result.is_error)
                self.assertEqual(result.structured_content["error"]["code"], "permission_denied")
                self.assertEqual(
                    [row[0] for row in self.ssis.calls], ["identities", "elements", "values"]
                )
                self.assertEqual(
                    [urlsplit(path).path for path, _ in self.server.seen],
                    ["/api/v1/metadata/terminologies", "/api/v1/concept/ncit_26.06e/C1"],
                )
                self.assertEqual(self.mapping_paths(), [])

    def test_both_callers_read_pinned_maps_and_preserve_original_mapping_fields(self):
        # Given a valid empty term search but one exact GDC map, both registry
        # callers deliver the exact literal and the two actual request origins.
        for operation in ("resolve_stored_value", "ground_value"):
            with self.subTest(operation=operation):
                result = self.call_gdc(operation)
                self.assertEqual(
                    [value["value"] for value in result["storedValues"]], [" exact literal "]
                )
                value = result["storedValues"][0]
                self.assertEqual(value["field"], "diagnosis")
                self.assertEqual(
                    value["source"], {"mapset": "NCIt_Maps_To_GDC", "version": "26.06e"}
                )
                origin = value["provenance"]
                self.assertEqual(origin["sourceUri"], self.server.url + MAPS_PATH)
                self.assertEqual(origin["upstream"]["map"], self.maps[0])
                self.assertEqual(
                    origin["upstream"]["mapset"],
                    {"sourceUri": self.server.url + MAPSET_PATH, "record": self.mapset},
                )
                self.assertEqual(origin["attribution"], "mapping attribution")
                self.assertNotIn("sourceTerminologyVersion", origin["upstream"]["map"])
                self.assertNotIn("mapsetCode", origin["upstream"]["map"])
                self.assertEqual(self.mapping_paths(), [MAPSET_PATH, MAPS_PATH])

    def test_a_gdc_map_of_another_map_set_is_refused_and_not_attributed_to_the_verified_one(self):
        for operation in ("resolve_stored_value", "ground_value"):
            for named, accepted in (
                ("NCIt_Maps_To_GDC", True),
                (None, True),
                ("", True),
                ("Other_Map", False),
                (7, False),
            ):
                with self.subTest(operation=operation, mapset=named):
                    self.maps[0]["mapsetCode"] = named
                    result = self.secured_call(operation, CAPABILITIES).structured_content
                    if accepted:
                        (value,) = result["storedValues"]
                        self.assertEqual(value["source"]["mapset"], "NCIt_Maps_To_GDC")
                    else:
                        self.assertEqual(set(result), {"error"})
                        self.assertEqual(result["error"]["code"], "upstream_unavailable")
                        self.assertEqual(result["error"]["details"]["surface"], "evs")

    def test_a_gdc_answer_names_its_release_and_the_licence_text_of_the_map_set(self):
        self.mapset["licenseText"] = "map set attribution"
        del self.maps[0]["licenseText"]
        gdc_map = self.maps[0]
        for maps in ([gdc_map], []):
            with self.subTest(maps=len(maps)):
                self.maps = maps
                result = invoke(
                    self.context, "resolve_stored_value", conceptCode="C1", commons="GDC"
                )
                self.assertEqual(len(result["storedValues"]), len(maps))
                # Only an answer without values carries the provenance itself.
                (item,) = result["storedValues"] or [result]
                origin = item["provenance"]
                self.assertEqual(
                    origin["release"],
                    {"terminology": "ncit", "identifier": "26.06e", "date": "2026-06-29"},
                )
                self.assertEqual(origin["attribution"], "map set attribution")

    def test_a_code_evs_has_no_maps_for_is_named_as_the_thing_to_check(self):
        self.maps = None

        result = self.secured_call("resolve_stored_value", CAPABILITIES)

        self.assertTrue(result.is_error)
        error = result.structured_content["error"]
        self.assertEqual((error["code"], error["details"]["status"]), ("upstream_unavailable", 404))
        self.assertIn("no concept C1 in ncit_26.06e", error["message"])
        self.assertIn("Check the code with `get_concept`", error["message"])
        self.assertNotIn("Retry later", error["message"])
        self.assertNotIn("NCI_SIP_EVS_BASE_URL", error["message"])

    def test_a_credential_inside_the_unknown_code_does_not_reach_the_answer(self):
        key = "94711206"
        self.context.evs = EVSClient(
            self.server.url, max_attempts=1, license_key=key, user_agent=product_user_agent()
        )

        result = invoke(
            self.context,
            "resolve_stored_value",
            conceptCode=f"C1{key}",
            commons="GDC",
            release="26.06e",
        )

        error = result["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertIn("no concept C1[redacted] in ncit_26.06e", error["message"])
        self.assertIn("Check the code with `get_concept`", error["message"])
        self.assertNotIn(key, json.dumps(result))

    def test_empty_gdc_hop_still_names_the_exact_maps_and_mapset_reads(self):
        self.maps = []
        for operation in ("resolve_stored_value", "ground_value"):
            with self.subTest(operation=operation):
                result = self.call_gdc(operation)
                self.assertEqual(result["storedValues"], [])
                origin = result["provenance"]
                if operation == "ground_value":
                    self.assertIn("gdc", origin["upstream"])
                    origin = origin["upstream"]["gdc"]
                    self.assertEqual(len(result["dataElements"]), 1)
                    self.assertEqual(len(result["permissibleValues"]), 1)
                self.assertEqual(origin["sourceUri"], self.server.url + MAPS_PATH)
                self.assertEqual(origin["upstream"]["mapset"]["record"], self.mapset)
                self.assertEqual(self.mapping_paths(), [MAPSET_PATH, MAPS_PATH])

    def test_exact_gdc_row_count_keeps_the_two_written_overflow_contracts(self):
        template = self.maps[0]
        for count in (1000, 1001):
            with self.subTest(count=count):
                self.maps = [template | {"targetName": str(index)} for index in range(count)]
                direct = self.call_gdc("resolve_stored_value")
                if count > GDC_BOUND:
                    self.assertIn("error", direct)
                    self.assertEqual(direct["error"]["code"], "bound_exceeded")
                    self.assertEqual(
                        direct["error"]["details"],
                        {"bound": "results", "limit": 1000, "reached": 1001},
                    )
                    self.assertNotIn("storedValues", direct)
                else:
                    self.assertEqual(len(direct["storedValues"]), 1000)
                    self.assertEqual(direct["evidence"]["coverage"], 1000)
                ground = self.call_gdc("ground_value")
                self.assertEqual(len(ground["storedValues"]), 1000)
                self.assertEqual(len(ground["dataElements"]), 1)
                self.assertEqual(len(ground["permissibleValues"]), 1)
                self.assertEqual(ground["truncation"]["occurred"], count > GDC_BOUND)
                if count > GDC_BOUND:
                    self.assertEqual(
                        ground["truncation"]["perHop"]["storedValues"],
                        {
                            "occurred": True,
                            "bound": "results",
                            "limit": 1000,
                            "reached": 1000,
                            "omitted": 1,
                            "exact": False,
                        },
                    )
                    self.assertEqual(
                        ground["truncation"]["perHop"]["dataElements"], {"occurred": False}
                    )
                self.assertEqual(self.mapping_paths(), [MAPSET_PATH, MAPS_PATH])

    def test_other_mapping_targets_do_not_consume_the_gdc_bound(self):
        self.maps = [self.maps[0]] + [self.maps[1]] * 1001
        for operation in ("resolve_stored_value", "ground_value"):
            with self.subTest(operation=operation):
                result = self.call_gdc(operation)
                self.assertEqual(
                    [value["value"] for value in result["storedValues"]], [" exact literal "]
                )
                self.assertEqual(self.mapping_paths(), [MAPSET_PATH, MAPS_PATH])

    def test_a_gdc_row_is_only_a_value_of_the_concept_and_release_it_names(self):
        own = self.maps[0] | {
            "source": "ncit",
            "sourceCode": "C1",
            "sourceTerminologyVersion": "26.06e",
            "target": "GDC",
        }
        inward = self.maps[1] | {"sourceCode": "C00", "targetCode": "C1"}
        # A GDC row is no map into the concept, also when only its label names the target.
        compact = {key: value for key, value in own.items() if key != "target"}
        for row, code in (
            (own, None),
            (own | {"sourceCode": "C2"}, "upstream_unavailable"),
            (own | {"source": "icd10"}, "upstream_unavailable"),
            (own | {"sourceCode": "C2", "targetCode": "C1"}, "upstream_unavailable"),
            (compact | {"sourceCode": "C2", "targetCode": "C1"}, "upstream_unavailable"),
            (own | {"sourceTerminologyVersion": "26.05d"}, "release_mismatch"),
        ):
            self.maps = [own, row, inward]
            for operation in ("resolve_stored_value", "ground_value"):
                with self.subTest(operation=operation, code=code):
                    result = self.call_gdc(operation)
                    if code is None:
                        self.assertEqual(
                            [value["value"] for value in result["storedValues"]],
                            [" exact literal "] * 2,
                        )
                    else:
                        self.assertEqual(set(result), {"error"})
                        self.assertEqual(result["error"]["code"], code)

    def test_mapset_release_mismatch_precedes_the_exact_mapping_request(self):
        self.mapset["version"] = "26.05d"
        for operation in ("resolve_stored_value", "ground_value"):
            with self.subTest(operation=operation):
                result = self.call_gdc(operation)
                self.assertEqual(set(result), {"error"})
                self.assertEqual(result["error"]["code"], "release_mismatch")
                self.assertEqual(result["error"]["details"]["served"], ["26.05d"])
                self.assertEqual(self.mapping_paths(), [MAPSET_PATH])
