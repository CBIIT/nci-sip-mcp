"""The Shared SI descendant guard at the real MCP and HTTP caller boundaries."""

import json
from unittest.mock import patch
from urllib.parse import parse_qs

from fakes import FakeSSIS
from nci_sip_mcp.config import Settings
from nci_sip_mcp.ssis import SSISClient
from nci_sip_mcp.traffic_identity import product_user_agent
from test_http_client import Reply, ServerTestCase
from test_seam import element
from test_server import ServerFixture


def sparql(rows):
    return Reply(body=json.dumps({"results": {"bindings": rows}}).encode())


def count_row(count):
    return {
        "count": {
            "type": "typed-literal",
            "value": str(count),
            "datatype": "http://www.w3.org/2001/XMLSchema#integer",
        }
    }


@patch("nci_sip_mcp.server.configure_logging")
class DescendantClosureTest(ServerFixture, ServerTestCase):
    def setUp(self):
        super().setUp()
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.elements = [element(123)]

    def find(self, **arguments):
        return self.session(
            lambda client: client.call_tool(
                "find_data_elements_for_concept",
                {"conceptCode": "C3262", "release": "26.06e"} | arguments,
            )
        )

    def test_oversized_closure_refuses_before_element_or_value_joins(self, _):
        # Given more than 1,000 distinct closure concepts including the start,
        # expansion must not issue a data-element join, regardless of the value flag.
        for values in (False, True):
            with self.subTest(include_values=values):
                self.context.ssis.calls.clear()
                self.context.ssis.closure_count = 1001
                result = self.find(expandDescendants=True, includePermissibleValues=values)
                self.assertTrue(result.is_error, result.content)
                error = result.structured_content["error"]
                self.assertEqual(error["code"], "bound_exceeded")
                self.assertEqual(
                    error["details"], {"bound": "closure_concepts", "limit": 1000, "reached": 1001}
                )
                self.assertEqual(self.context.ssis.calls, [("identities",), ("closure", "C3262")])
                self.assertNotIn("dataElements", result.structured_content)

    def test_boundary_closure_still_returns_records_and_checks_only_once(self, _):
        for count in (1, 1000):
            with self.subTest(closure=count):
                self.context.ssis.calls.clear()
                self.context.ssis.closure_count = count
                result = self.find(expandDescendants=True, includePermissibleValues=True)
                self.assertFalse(result.is_error, result.content)
                self.assertEqual(
                    result.structured_content["dataElements"][0]["dataElement"]["publicId"], "123"
                )
                self.assertEqual(
                    self.context.ssis.calls,
                    [
                        ("identities",),
                        ("closure", "C3262"),
                        ("elements", "C3262", True, 1000),
                        ("values", "C3262", True, 999),
                    ],
                )

    def test_exact_lookup_does_not_count_or_require_hierarchy_alignment(self, _):
        self.context.ssis.closure_count = 1001
        self.context.ssis.graphs[0]["version"] = "older"
        result = self.find()
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(
            result.structured_content["dataElements"][0]["dataElement"]["publicId"], "123"
        )
        self.assertEqual(
            self.context.ssis.calls, [("identities",), ("elements", "C3262", False, 1000)]
        )

    def test_published_schema_describes_the_fixed_guard_without_a_new_parameter(self, _):
        listing = self.session(lambda client: client.list_tools())
        tool = next(tool for tool in listing.tools if tool.name == "find_data_elements_for_concept")
        properties = tool.input_schema["properties"]
        self.assertEqual(
            set(properties),
            {
                "conceptCode",
                "terminology",
                "release",
                "expandDescendants",
                "includePermissibleValues",
                "limit",
                "cursor",
            },
        )
        self.assertIn(
            "1,000 distinct closure concepts", properties["expandDescendants"]["description"]
        )
        self.assertIn("including the start", properties["expandDescendants"]["description"])
        self.assertIn("bound_exceeded", tool.description)

    def test_real_count_query_touches_only_ncit_before_any_cadsr_join(self, _):
        bindings = [
            {
                key: {"type": "uri" if key == "graph" else "literal", "value": value}
                for key, value in graph.items()
            }
            for graph in self.context.ssis.graphs
        ]
        self.context.ssis.closure_count = 1001
        count = self.context.ssis.count_descendant_concepts("C3262")
        server = self.serve(sparql(bindings), sparql([count_row(count)]))
        self.context.ssis = SSISClient(
            Settings(ssis_sparql_url=server.url), user_agent=product_user_agent()
        )
        result = self.find(expandDescendants=True, includePermissibleValues=True)
        self.assertTrue(result.is_error, result.content)
        self.assertEqual(result.structured_content["error"]["code"], "bound_exceeded")
        queries = [parse_qs(body.decode())["query"][0] for body in server.bodies]
        self.assertEqual(len(queries), 2)
        expected = (
            "SELECT (COUNT(DISTINCT ?concept) AS ?count) WHERE { "
            "GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> "
            "{ ?concept rdfs:subClassOf* ncit:C3262 . } }"
        )
        self.assertEqual(
            queries[1].split("SELECT", 1)[1].split(), expected.removeprefix("SELECT").split()
        )

    def test_malformed_aggregate_counts_never_admit_a_join(self, _):
        malformed = (
            [],
            [{}],
            [count_row("-1")],
            [count_row("1.5")],
            [count_row(1), count_row(2)],
            [{"count": {"type": "uri", "value": "1"}}],
            [count_row("9" * 5000)],
        )
        graphs = FakeSSIS(self.settings).graphs
        bindings = [
            {
                key: {"type": "uri" if key == "graph" else "literal", "value": value}
                for key, value in graph.items()
            }
            for graph in graphs
        ]
        for rows in malformed:
            with self.subTest(count_rows=rows):
                server = self.serve(sparql(bindings), sparql(rows))
                self.context.ssis = SSISClient(
                    Settings(ssis_sparql_url=server.url), user_agent=product_user_agent()
                )
                result = self.find(expandDescendants=True)
                self.assertTrue(result.is_error, result.content)
                self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
                self.assertEqual(len(server.bodies), 2)
                self.assertNotIn("dataElements", result.structured_content)
