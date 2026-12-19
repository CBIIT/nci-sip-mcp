"""Nested work limits at the real MCP boundary, with contract-crafted HTTP responses."""

import json
from unittest.mock import patch

from jsonschema import Draft202012Validator

from fakes import FakeResponse, cde_response, cde_row, vm_row
from test_server import ServerFixture


def matching_reply(request, _timeout):
    body = json.loads(request.data)
    if isinstance(body, dict):
        response = cde_response(body["entity"], [cde_row()])
    else:
        response = {
            "matchResults": [
                {"name": item["name"], "matches": [vm_row(matchedName=item["name"])]}
                for item in body
            ]
        }
    return FakeResponse(json.dumps(response).encode())


def request_bodies(opened):
    return [json.loads(call.args[0].data) for call in opened.call_args_list]


class InputBoundsTest(ServerFixture):
    def test_nested_list_descriptions_keep_field_meaning_and_all_limits(self):
        listing = self.session(lambda client: client.list_tools())
        schemas = {tool.name: tool.input_schema for tool in listing.tools}
        for tool, record, field, meaning, text_maximum in (
            (
                "harmonize_data_dictionary",
                "DictionaryColumn",
                "sampleValues",
                (
                    'Example values of the column, for example ["male", "female"]; they are '
                    "aligned to value meanings."
                ),
                10000,
            ),
            (
                "match_data_elements",
                "MatchEntity",
                "permissibleValues",
                'Values it may take, for example ["Stage I", "Stage II"].',
                2000,
            ),
        ):
            with self.subTest(tool=tool):
                description = schemas[tool]["$defs"][record]["properties"][field].get("description")
                self.assertEqual(
                    description,
                    meaning + " At most 10 items (provisional owner-selected work limit, "
                    "not measured platform capacity); excess is invalid_request before "
                    "any upstream work, never truncated. Omitted and empty lists are unchanged."
                    + f" At most {text_maximum} Unicode code points per text value; longer input "
                    "is refused with invalid_request before upstream or index work, "
                    "never shortened.",
                )

    def test_oversized_search_is_invalid_before_any_evs_request(self):
        with patch.object(self.evs, "search_concepts", create=True, return_value=(0, [])):
            failed, result = self.call("search_concepts", query="a" * 1001, mode="lexical")
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "invalid_request")
        self.assertEqual(self.evs.calls, [])


@patch("nci_sip_mcp.server.configure_logging")
class NestedValueLimitsTest(ServerFixture):
    def test_eleven_values_in_a_later_record_are_refused_before_any_upstream_call(self, _):
        for tool, argument, field in (
            ("harmonize_data_dictionary", "columns", "sampleValues"),
            ("match_data_elements", "entities", "permissibleValues"),
        ):
            with (
                self.subTest(tool=tool),
                patch("nci_sip_mcp.http_client._open", side_effect=matching_reply) as opened,
            ):
                failed, result = self.call(
                    tool,
                    **{argument: [{"name": "First"}, {"name": "Second", field: ["v"] * 11}]},
                )
                self.assertTrue(failed, result)
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], f"{argument}.{field}")
                self.assertEqual(
                    result["error"]["details"]["reason"], "Use at most 10 items; never truncated"
                )
                self.assertEqual(opened.call_count, 0)
                self.assertEqual(self.evs.calls, [])

    def test_ten_permissible_values_per_entity_reach_cde_match_unchanged(self, _):
        values = [f"Value {i} é" for i in range(10)]
        with patch("nci_sip_mcp.http_client._open", side_effect=matching_reply) as opened:
            failed, result = self.call(
                "match_data_elements",
                entities=[
                    {"name": name, "permissibleValues": values} for name in ("First", "Second")
                ],
            )
        self.assertFalse(failed, result)
        self.assertEqual([match["entity"] for match in result["matches"]], ["First", "Second"])
        self.assertEqual(
            request_bodies(opened),
            [
                {"entity": name, "pvvmData": [{"name": value} for value in values]}
                for name in ("First", "Second")
            ],
        )

    def test_ten_samples_per_column_keep_every_alignment_and_the_vm_batch(self, _):
        values = [f"Value {i} é" for i in range(10)]
        with patch("nci_sip_mcp.http_client._open", side_effect=matching_reply) as opened:
            failed, result = self.call(
                "harmonize_data_dictionary",
                columns=[{"name": name, "sampleValues": values} for name in ("First", "Second")],
            )
        self.assertFalse(failed, result)
        self.assertEqual([column["name"] for column in result["columns"]], ["First", "Second"])
        self.assertEqual(
            [
                [match["value"] for match in column["permissibleValueAlignment"]]
                for column in result["columns"]
            ],
            [values, values],
        )
        self.assertEqual(
            request_bodies(opened),
            [{"entity": "First"}, {"entity": "Second"}, [{"name": value} for value in values]],
        )

    def test_omitted_and_empty_nested_lists_keep_their_matching_meaning(self, _):
        for tool, argument, field, bodies in (
            (
                "harmonize_data_dictionary",
                "columns",
                "sampleValues",
                [{"entity": "First"}, {"entity": "Second"}],
            ),
            (
                "match_data_elements",
                "entities",
                "permissibleValues",
                [{"entity": "First"}, {"entity": "Second", "pvvmData": []}],
            ),
        ):
            with (
                self.subTest(tool=tool),
                patch("nci_sip_mcp.http_client._open", side_effect=matching_reply) as opened,
            ):
                failed, result = self.call(
                    tool, **{argument: [{"name": "First"}, {"name": "Second", field: []}]}
                )
                self.assertFalse(failed, result)
                self.assertEqual(request_bodies(opened), bodies)

    def test_published_nested_list_schemas_allow_ten_and_empty_but_not_eleven(self, _):
        listing = self.session(lambda client: client.list_tools())
        tools = {tool.name: tool.input_schema for tool in listing.tools}
        for tool, argument, record, field in (
            ("harmonize_data_dictionary", "columns", "DictionaryColumn", "sampleValues"),
            ("match_data_elements", "entities", "MatchEntity", "permissibleValues"),
        ):
            with self.subTest(tool=tool):
                schema = tools[tool]
                self.assertEqual(schema["$defs"][record]["properties"][field].get("maxItems"), 10)
                validator = Draft202012Validator(schema)
                self.assertTrue(validator.is_valid({argument: [{"name": "Q"}]}))
                self.assertTrue(validator.is_valid({argument: [{"name": "Q", field: []}]}))
                self.assertTrue(validator.is_valid({argument: [{"name": "Q", field: ["v"] * 10}]}))
                self.assertFalse(validator.is_valid({argument: [{"name": "Q", field: ["v"] * 11}]}))
