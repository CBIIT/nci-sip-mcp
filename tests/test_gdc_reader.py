"""Exact GDC mapping requests through registry callers and a real local HTTP server."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from urllib.parse import urlsplit

from fakes import FakeSSIS, concept, terminology_row
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.traffic_identity import product_user_agent
from test_http_client import Reply, ServerTestCase
from test_seam import NCIT, element

MAPSET_PATH = "/api/v1/mapset/NCIt_Maps_To_GDC"
MAPS_PATH = "/api/v1/concept/ncit_26.06e/C1/maps"
GDC_BOUND = 1000


class ExactGdcReaderTest(ServerTestCase):
    def setUp(self):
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
        if path not in payloads:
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

    def test_mapset_release_mismatch_precedes_the_exact_mapping_request(self):
        self.mapset["version"] = "26.05d"
        for operation in ("resolve_stored_value", "ground_value"):
            with self.subTest(operation=operation):
                result = self.call_gdc(operation)
                self.assertEqual(set(result), {"error"})
                self.assertEqual(result["error"]["code"], "release_mismatch")
                self.assertEqual(result["error"]["details"]["served"], ["26.05d"])
                self.assertEqual(self.mapping_paths(), [MAPSET_PATH])
