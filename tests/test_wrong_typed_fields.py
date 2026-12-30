"""MCP returns one error record for an invalid server or source field."""

import json
from dataclasses import replace
from typing import NotRequired, TypedDict
from unittest.mock import patch

from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter

from fakes import (
    FakeResponse,
    captured,
    concept,
    field_nodes,
    primary_element,
    records,
    terminology_row,
)
from nci_sip_mcp.context import Context
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.registry import OPERATIONS, SPECS, ToolSpec
from nci_sip_mcp.release import current_release
from nci_sip_mcp.results import ErrorResult
from nci_sip_mcp.traffic_identity import product_user_agent
from nci_sip_mcp.validation import SERVER_ANSWER_FIELDS
from test_server import ServerFixture

CONCEPT = {"terminology": "ncit", "release": "26.06e", "code": "C1"}


class Release(TypedDict):
    identifier: str


class Row(TypedDict):
    code: int | str
    release: Release


class Report(TypedDict):
    rows: list[Row]
    notes: NotRequired[list[Row] | str]


def answer_selectors(schema):
    """Each way SERVER_ANSWER_FIELDS can name a record or field of one answer schema."""
    # call_tool also publishes an open shape without a name; each target names its own answer.
    for answer in (shape for shape in schema["anyOf"] if "$ref" in shape):
        record = answer["$ref"].rpartition("/")[2]
        yield f"{record}.*"
        for path, _ in field_nodes(answer, schema["$defs"]):
            if path:
                names = [record, *path.replace("[]", "").split(".")]
                yield from (names[-1], ".".join(names[-2:]), f"{names[1]}.*")


class WrongTypedFieldTest(ServerFixture):
    """Only listed server-built fields change the default refusal."""

    def setUp(self):
        super().setUp()
        self.evs.concepts = {
            "C1": concept("C1", active=True, children=[{"code": "C2", "name": "Child"}]),
            "C2": concept("C2", active=True),
        }

    def assert_one_error_record(self, tool, arguments, field, code="upstream_unavailable"):
        """The caller, the text content and the audit record all tell the same failure."""
        with captured() as stream:
            result = self.session(
                lambda client: client.call_tool(tool, arguments, meta={"correlationId": "typed-1"})
            )
        self.assertTrue(result.is_error)
        self.assertEqual(json.loads(result.content[0].text), result.structured_content)
        error = result.structured_content["error"]
        if code == "internal_error":
            message = (
                f"The server built an unusable value for {field}. "
                "Report the field to the service operator."
            )
        else:
            message = (
                f"A source returned an unusable value for {field}. "
                "Retry later; if it persists, report the field to the service operator."
            )
        self.assertEqual(
            (error["code"], error["message"], error["correlationId"]), (code, message, "typed-1")
        )
        (completed,) = records(stream)
        self.assertEqual(
            (completed["status"], completed["responseCode"], completed["correlationId"]),
            ("error", code, "typed-1"),
        )
        self.assertIsNone(completed["errorType"])
        (failed,) = records(stream, "call_failed")
        self.assertEqual(failed["responseCode"], code)

    def answer_schemas(self):
        schemas = []
        for mode in ("typed", "compact"):
            self.settings = replace(self.settings, mcp_tool_mode=mode)
            listing = self.session(lambda client: client.list_tools())
            schemas += [tool.output_schema for tool in listing.tools]
        # MCP publishes no output schema for a resource, so take the type its answer is checked by.
        return schemas + [TypeAdapter(spec.output).json_schema() for spec in SPECS if spec.uri]

    def test_every_listed_server_field_names_a_field_or_record_of_an_answer(self):
        named = {name for schema in self.answer_schemas() for name in answer_selectors(schema)}
        for selector in sorted(SERVER_ANSWER_FIELDS):
            with self.subTest(selector=selector):
                self.assertIn(selector, named)

    def test_bad_server_provenance_does_not_blame_the_source(self):
        failed, answer = self.call("get_concept", **CONCEPT)
        self.assertFalse(failed, answer)
        answer["provenance"]["retrievedAt"] = 7
        for value, field in (
            (answer, "provenance.retrievedAt"),
            (answer | {"provenance": 7}, "provenance"),
        ):
            with (
                self.subTest(field=field),
                patch("nci_sip_mcp.content.project_concept", return_value=value),
            ):
                self.assert_one_error_record("get_concept", CONCEPT, field, "internal_error")

    def test_bad_channel_of_a_resolved_release_does_not_blame_the_source(self):
        selected = replace(current_release(self.evs, "ncit", "monthly"), channel=7)
        with patch("nci_sip_mcp.handlers.current_release", return_value=selected):
            self.assert_one_error_record(
                "resolve_release", {"terminology": "ncit"}, "channel", "internal_error"
            )

    def test_bad_field_inside_a_truncation_record_does_not_blame_the_source(self):
        with patch("nci_sip_mcp.content._truncation", return_value={"occurred": 7}):
            self.assert_one_error_record(
                "get_concept_hierarchy",
                CONCEPT | {"direction": "child"},
                "truncation.occurred",
                "internal_error",
            )

    def test_missing_name_and_active_do_not_blame_the_error_arm(self):
        failed, answer = self.call("get_concept", **CONCEPT)
        self.assertFalse(failed, answer)
        del answer["name"], answer["active"]
        with patch("nci_sip_mcp.content.project_concept", return_value=answer):
            self.assert_one_error_record("get_concept", CONCEPT, "name")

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
            ("list_terminologies", {}, {"version": 26.09}, "terminologies.0.release"),
        ):
            with self.subTest(tool=tool):
                self.evs.rows = [terminology_row() | fields]
                self.assert_one_error_record(tool, arguments, named)

    def test_source_release_date_inside_provenance_still_blames_the_source(self):
        self.evs.rows = [terminology_row() | {"date": 7}]
        self.assert_one_error_record(
            "get_concept", {"terminology": "ncit", "code": "C1"}, "provenance.release.date"
        )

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

    def test_the_message_names_the_step_in_the_answer_that_breaks_the_schema(self):
        # The output check is the last one before the client, so it must also name faults that
        # today's handlers rule out, and never a pydantic branch label such as `list[Row]`.
        sound = {"code": "C1", "release": {"identifier": "26.06e"}}
        cases = {
            "a missing field": (
                {"rows": [sound, {"code": "C2", "release": {}}]},
                "rows.1.release.identifier",
            ),
            "a wrong type after a missing field": (
                {"rows": [{"release": {"identifier": 7}}]},
                "rows.0.release.identifier",
            ),
            "a field of several types": ({"rows": [sound | {"code": 7.5}]}, "rows.0.code"),
            "a list among several types": (
                {"rows": [], "notes": [sound, sound | {"code": 7.5}]},
                "notes.1.code",
            ),
            "no object at all": (["C1"], "the answer"),
        }
        answers = {case: answer for case, (answer, _) in cases.items()}

        def report(context: Context, case: str):
            return answers[case]

        spec = ToolSpec(report, "evs", Report | ErrorResult, False, name="report")
        with (
            patch("nci_sip_mcp.server.SPECS", (spec,)),
            patch.dict(OPERATIONS, {spec.operation: spec}),
        ):
            for case, (_, named) in cases.items():
                with self.subTest(case):
                    arguments = {"case": case}
                    result = self.session(lambda client, a=arguments: client.call_tool("report", a))
                    error = result.structured_content["error"]
                    self.assertEqual(error["code"], "upstream_unavailable")
                    self.assertEqual(
                        error["message"],
                        f"A source returned an unusable value for {named}. "
                        "Retry later; if it persists, report the field to the service operator.",
                    )

    def test_a_resource_with_a_wrong_typed_field_is_refused_and_not_served(self):
        self.evs.concepts["C1"]["conceptStatus"] = 7
        with captured() as stream, self.assertRaises(MCPError) as raised:
            self.read("ncit://concept/26.06e/C1")
        error = json.loads(str(raised.exception))["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        (completed,) = records(stream)
        self.assertEqual(completed["responseCode"], "upstream_unavailable")
        self.assertEqual(completed["correlationId"], error["correlationId"])
