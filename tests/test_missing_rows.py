"""EVS rows that a reply promises but does not hold are an error, never an empty success."""

import json
from pathlib import Path
from unittest.mock import patch

from fakes import FakeResponse, concept
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.traffic_identity import product_user_agent
from test_server import ServerFixture

VALUE_SET = Path(__file__).parents[1] / "acceptance/fixtures/recorded/evs-fhir/expand-c85492.json"
ABSENT = object()


class MissingRowsTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )

    def answer(self, body, tool, **arguments):
        with patch(
            "nci_sip_mcp.http_client._open",
            side_effect=lambda *_args, **_kwargs: FakeResponse(json.dumps(body).encode()),
        ):
            return self.session(lambda client: client.call_tool(tool, arguments))

    def children(self, **fields):
        row = {key: value for key, value in fields.items() if value is not ABSENT}
        return self.answer(
            [concept("C1", active=True, **row)],
            "get_concept_hierarchy",
            terminology="ncit",
            release="26.06e",
            code="C1",
            direction="child",
        )

    def expansion(self, expansion):
        raw = json.loads(VALUE_SET.read_text())["response"]["body"] | {"expansion": expansion}
        return self.answer(
            raw, "expand_value_set", terminology="ncit", release="26.09d", code="C85492"
        )

    def assert_unavailable(self, result):
        self.assertTrue(result.is_error, result.content[0].text)
        self.assertEqual(set(result.structured_content), {"error"})
        self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")

    def test_a_concept_marked_as_having_children_without_any_is_refused(self):
        for value in (ABSENT, None, []):
            with self.subTest(children=value):
                result = self.children(leaf=False, children=value)
                self.assert_unavailable(result)
                self.assertEqual(
                    result.structured_content["error"]["message"],
                    "EVS says a concept has children but sent none. "
                    "Retry later; if it persists, check NCI_SIP_EVS_BASE_URL.",
                )

    def test_a_concept_marked_as_having_children_is_answered_with_them(self):
        family = [
            concept("C1", active=True, leaf=False, children=[{"code": "C2", "name": "Child"}]),
            concept("C2", active=True, leaf=True),
        ]
        arguments = {"terminology": "ncit", "release": "26.06e", "code": "C1"}
        with patch(
            "nci_sip_mcp.http_client._open",
            side_effect=lambda request, *_args, **_kwargs: FakeResponse(
                json.dumps([row for row in family if row["code"] in request.full_url]).encode()
            ),
        ):
            result = self.session(
                lambda client: client.call_tool(
                    "get_concept_hierarchy", arguments | {"direction": "child"}
                )
            )
        self.assertFalse(result.is_error, result.content[0].text)
        self.assertEqual([node["code"] for node in result.structured_content["nodes"]], ["C2"])

    def test_a_concept_not_marked_as_having_children_may_have_none(self):
        for leaf in (True, None, ABSENT):
            for value in (ABSENT, None, []):
                with self.subTest(leaf=leaf, children=value):
                    result = self.children(leaf=leaf, children=value)
                    self.assertFalse(result.is_error, result.content[0].text)
                    self.assertEqual(result.structured_content["nodes"], [])

    def test_an_expansion_with_neither_members_nor_a_total_is_refused(self):
        for expansion in ({}, {"contains": None}, {"offset": 0}):
            with self.subTest(expansion=expansion):
                self.assert_unavailable(self.expansion(expansion))

    def test_an_expansion_that_states_that_it_is_empty_is_an_empty_success(self):
        for expansion in ({"total": 0}, {"contains": []}):
            with self.subTest(expansion=expansion):
                result = self.expansion(expansion)
                self.assertFalse(result.is_error, result.content[0].text)
                self.assertEqual(
                    (result.structured_content["members"], result.structured_content["total"]),
                    ([], 0),
                )
