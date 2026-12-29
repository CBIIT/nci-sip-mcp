"""A source field of the wrong type is one handled failure at the MCP boundary."""

import json
from unittest.mock import patch

from mcp.shared.exceptions import MCPError

from fakes import FakeResponse, captured, concept, primary_element, records, terminology_row
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.traffic_identity import product_user_agent
from test_server import ServerFixture

CONCEPT = {"terminology": "ncit", "release": "26.06e", "code": "C1"}


class WrongTypedFieldTest(ServerFixture):
    """The handlers pass these fields through, so only the published schema names their type."""

    def setUp(self):
        super().setUp()
        self.evs.concepts = {
            "C1": concept("C1", active=True, children=[{"code": "C2", "name": "Child"}]),
            "C2": concept("C2", active=True),
        }

    def assert_one_error_record(self, tool, arguments, field):
        """The caller, the text content and the audit record all tell the same failure."""
        with captured() as stream:
            result = self.session(
                lambda client: client.call_tool(tool, arguments, meta={"correlationId": "typed-1"})
            )
        self.assertTrue(result.is_error)
        self.assertEqual(json.loads(result.content[0].text), result.structured_content)
        error = result.structured_content["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertEqual(error["correlationId"], "typed-1")
        self.assertIn(f" {field}. ", error["message"])
        (completed,) = records(stream)
        self.assertEqual(
            (completed["responseCode"], completed["correlationId"], completed["errorType"]),
            ("upstream_unavailable", "typed-1", None),
        )
        self.assertEqual(len(records(stream, "call_failed")), 1)

    def test_a_concept_field_of_the_wrong_type_is_one_error_record(self):
        cases = (
            ("get_concept", CONCEPT, "C1", {"conceptStatus": 7}, "status"),
            (
                "get_concepts",
                {"terminology": "ncit", "release": "26.06e", "codes": ["C1", "C2"]},
                "C2",
                {"conceptStatus": ["DEFAULT"]},
                "concepts.1.status",
            ),
            (
                "get_concept_hierarchy",
                CONCEPT | {"direction": "child"},
                "C2",
                {"conceptStatus": {"value": "DEFAULT"}},
                "nodes.0.status",
            ),
            (
                "get_concept_hierarchy",
                CONCEPT | {"direction": "child"},
                "C2",
                {"name": 7},
                "nodes.0.name",
            ),
            ("resolve_retired_code", CONCEPT, "C1", {"conceptStatus": True}, "status"),
            (
                "expand_cohort",
                {"conceptCode": "C1", "release": "26.06e"},
                "C1",
                {"conceptStatus": 7},
                "status",
            ),
        )
        for tool, arguments, code, fields, named in cases:
            with self.subTest(tool=tool, fields=fields):
                sound = self.evs.concepts[code]
                self.evs.concepts[code] = sound | fields
                try:
                    self.assert_one_error_record(tool, arguments, named)
                finally:
                    self.evs.concepts[code] = sound

    def test_a_found_concept_with_a_field_of_the_wrong_type_is_one_error_record(self):
        found = concept("C1", active=True) | {"conceptStatus": 7}
        body = json.dumps({"total": 1, "concepts": [found]}).encode()
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        with patch("nci_sip_mcp.http_client._open", return_value=FakeResponse(body)):
            self.assert_one_error_record(
                "search_concepts",
                {"terminology": "ncit", "release": "26.06e", "query": "a", "mode": "lexical"},
                "results.0.concept.status",
            )

    def test_the_concept_of_a_value_with_a_field_of_the_wrong_type_is_one_error_record(self):
        meaning = {
            "conceptCode": "C1",
            "evsSource": "NCI_CONCEPT_CODE",
            "primaryIndicator": "Yes",
        }
        element = primary_element(publicId="123", value="Male", codes=[meaning])
        self.evs.concepts["C1"]["conceptStatus"] = 7
        with patch.object(self.context.cadsr, "get_data_element", return_value=element):
            self.assert_one_error_record(
                "get_concept_for_permissible_value",
                {"dataElementId": "123", "value": "Male", "release": "26.06e"},
                "status",
            )

    def test_a_release_field_of_the_wrong_type_is_one_error_record(self):
        for tool, arguments, fields, named in (
            ("resolve_release", {"terminology": "ncit"}, {"date": 7}, "date"),
            (
                "get_concept",
                {"terminology": "ncit", "code": "C1"},
                {"date": 7},
                "provenance.release.date",
            ),
            ("list_terminologies", {}, {"version": 26.09}, "terminologies.0.release"),
        ):
            with self.subTest(tool=tool):
                self.evs.rows = [terminology_row() | fields]
                self.assert_one_error_record(tool, arguments, named)

    def test_a_value_that_only_converts_to_the_published_type_is_one_error_record(self):
        # Python reads true as the integer 1; a client that checks the schema refuses it.
        code = "NCIt_Maps_To_GDC"
        with (
            patch.object(
                self.evs, "get_mapset_detail", return_value={"code": code, "version": "26.06e"}
            ),
            patch.object(
                self.evs, "get_mapset_entries", return_value=([{"mapsetCode": code}], True, None)
            ),
        ):
            self.assert_one_error_record("list_mapset_entries", {"mapsetCode": code}, "totalKnown")

    def test_a_resource_with_a_wrong_typed_field_is_refused_and_not_served(self):
        self.evs.concepts["C1"]["conceptStatus"] = 7
        with captured() as stream, self.assertRaises(MCPError) as raised:
            self.read("ncit://concept/26.06e/C1")
        error = json.loads(str(raised.exception))["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        (completed,) = records(stream)
        self.assertEqual(completed["responseCode"], "upstream_unavailable")
        self.assertEqual(completed["correlationId"], error["correlationId"])
