"""Published output leaves have one owner; a bad field is one handled MCP failure."""

import json
from collections import defaultdict
from dataclasses import replace
from functools import wraps
from typing import NotRequired, TypedDict
from unittest.mock import patch

from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter

from fakes import FakeResponse, captured, concept, primary_element, records, terminology_row
from nci_sip_mcp import registry, server
from nci_sip_mcp.answer_schema import answer_fields
from nci_sip_mcp.context import Context
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.models import ProvenanceEnvelope
from nci_sip_mcp.registry import OPERATIONS, ToolSpec
from nci_sip_mcp.results import ErrorResult
from nci_sip_mcp.traffic_identity import product_user_agent
from nci_sip_mcp.validation import SERVER_ANSWER_FIELDS, SOURCE_ANSWER_FIELDS
from test_server import ServerFixture

CONCEPT = {"terminology": "ncit", "release": "26.06e", "code": "C1"}
TOOL_INPUTS = {
    "get_concept": CONCEPT,
    "get_concepts": {"terminology": "ncit", "release": "26.06e", "codes": ["C1"]},
    "get_concept_subsets": CONCEPT,
    "get_concept_hierarchy": CONCEPT | {"direction": "child"},
    "get_concept_neighborhood": CONCEPT | {"kinds": ["child"]},
    "resolve_retired_code": CONCEPT,
    "expand_cohort": {"conceptCode": "C1", "release": "26.06e"},
    "list_relationships": {"terminology": "ncit", "release": "26.06e"},
    "get_data_element": {"publicId": "123"},
    "find_data_elements_for_concept": {"conceptCode": "C1"},
    "get_concept_for_permissible_value": {"dataElementId": "123", "value": "Male"},
    "get_code_map": {},
    "list_contexts": {},
    "list_classification_schemes": {},
    "match_data_elements": {"entities": [{"name": "A"}]},
    "match_value_meanings": {"values": ["A"]},
    "harmonize_data_dictionary": {"columns": [{"name": "Q", "sampleValues": ["A"]}]},
    "resolve_stored_value": {"conceptCode": "C1", "commons": "PDC"},
    "get_release_alignment": {},
    "resolve_registry_release": {},
    "resolve_release": {"terminology": "ncit"},
    "list_mapset_entries": {"mapsetCode": "NCIt_Maps_To_GDC"},
    "search_concepts": {"terminology": "ncit", "release": "26.06e", "query": "a"},
    "expand_value_set": CONCEPT,
    "search_tools": {"query": "get_concept", "detail": "schema"},
}
RESOURCE_INPUTS = {
    "crosswalk_resource": "cadsr://crosswalk/crdc",
    "index_resource": "ncit://index/manifest/26.06e",
}
# Keep these expectations independent of the ownership declarations they exercise.
REVIEWED_OWNERS = {
    "GraphConceptUse.role": (
        "find_data_elements_for_concept",
        ("dataElements", 0, "roles", 0, "role"),
        "upstream_unavailable",
    ),
    "RankedConcept.score": ("search_concepts", ("results", 0, "score"), "internal_error"),
    "Replacement.terminology": (
        "resolve_retired_code",
        ("replacements", 0, "terminology"),
        "internal_error",
    ),
    "ResolvedReleaseResult.terminology": ("resolve_release", ("terminology",), "internal_error"),
    "Edge.sourceTerminology": (
        "get_concept_neighborhood",
        ("edges", 0, "sourceTerminology"),
        "internal_error",
    ),
    "Edge.targetTerminology": (
        "get_concept_neighborhood",
        ("edges", 0, "targetTerminology"),
        "internal_error",
    ),
    "ExcludedCode.terminology": (
        "expand_cohort",
        ("excluded", 0, "terminology"),
        "internal_error",
    ),
}


def _broken_answer(path):
    # Give the validator one faulty value at the advertised path. Missing siblings are
    # not competing type faults. The real MCP adapter invokes this producer as usual.
    value = object()
    for step in reversed(path):
        value = [value] if isinstance(step, int) else {step: value}
    if path[0] == "error":
        value["error"] = {
            "code": "upstream_unavailable",
            "message": "Example refusal.",
            "correlationId": "owner-test",
        } | value["error"]
    return value


class Release(TypedDict):
    identifier: str


class Row(TypedDict):
    code: int | str
    release: Release


class Report(TypedDict):
    rows: list[Row]
    notes: NotRequired[list[Row] | str]


class WrongTypedFieldTest(ServerFixture):
    """The published output schema and field ownership determine the refusal."""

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

    def test_missing_server_retrieval_time_does_not_blame_the_source(self):
        original = ProvenanceEnvelope.to_dict

        def without_retrieval_time(envelope):
            value = original(envelope)
            del value["retrievedAt"]
            return value

        with patch.object(ProvenanceEnvelope, "to_dict", without_retrieval_time):
            self.assert_one_error_record(
                "get_concept", CONCEPT, "provenance.retrievedAt", "internal_error"
            )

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


class AnswerFieldsTest(ServerFixture):
    def output_schemas(self):
        listing = self.session(lambda client: client.list_tools())
        with patch.object(self, "settings", replace(self.settings, mcp_tool_mode="compact")):
            compact = self.session(lambda client: client.list_tools())
        schemas = {row.name: row.output_schema for row in (*listing.tools, *compact.tools)}
        for spec in registry.SPECS:
            if spec.uri and not spec.name:
                schemas[spec.operation] = TypeAdapter(spec.output).json_schema()
        return schemas

    def test_every_answer_leaf_has_exactly_one_owner(self):
        self.assertFalse(SERVER_ANSWER_FIELDS & SOURCE_ANSWER_FIELDS)
        leaves = set()
        ownership = defaultdict(set)
        for name, schema in self.output_schemas().items():
            for path, field in answer_fields(schema):
                leaves.add(field)
                ownership[name, path].add(field in SERVER_ANSWER_FIELDS)
        self.assertSetEqual(leaves, SERVER_ANSWER_FIELDS | SOURCE_ANSWER_FIELDS)
        self.assertFalse({key: owners for key, owners in ownership.items() if len(owners) != 1})

    def inject_tool(self, name, answer):
        spec = next(spec for spec in registry.SPECS if (spec.name or spec.operation) == name)
        handler = wraps(spec.handler)(lambda *_args, **_kwargs: answer)
        with patch.dict(registry.OPERATIONS, {spec.operation: replace(spec, handler=handler)}):
            if name in RESOURCE_INPUTS:
                with self.assertRaises(MCPError) as raised:
                    self.read(RESOURCE_INPUTS[name])
                return json.loads(str(raised.exception))["error"]
            return self.call_error(name, TOOL_INPUTS[name])

    def call_error(self, name, arguments):
        result = self.session(
            lambda client: client.call_tool(name, arguments, meta={"correlationId": "owner-test"})
        )
        self.assertTrue(result.is_error, result.content)
        self.assertEqual(json.loads(result.content[0].text), result.structured_content)
        return result.structured_content["error"]

    def inject_search(self, answer):
        original = server.search_spec

        def faulty(*args):
            spec = original(*args)
            return replace(spec, handler=wraps(spec.handler)(lambda *_args, **_kwargs: answer))

        with (
            patch.object(server, "search_spec", side_effect=faulty),
            patch.object(self, "settings", replace(self.settings, mcp_tool_mode="compact")),
        ):
            return self.call_error("search_tools", TOOL_INPUTS["search_tools"])

    def assert_field_error(self, name, path, answer, code):
        with captured() as stream:
            error = (
                self.inject_search(answer)
                if name == "search_tools"
                else self.inject_tool(name, answer)
            )
        field = ".".join(map(str, path))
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
        self.assertEqual((error["code"], error["message"]), (code, message))
        (completed,) = records(stream)
        self.assertEqual(
            (completed["status"], completed["responseCode"], completed["correlationId"]),
            ("error", code, error["correlationId"]),
        )
        (failed,) = records(stream, "call_failed")
        self.assertEqual(failed["responseCode"], code)

    def test_answer_field_ownership_drives_refusals_and_audit(self):
        # These details are published for serialised errors, not produced by checked handlers.
        checked = SERVER_ANSWER_FIELDS - {
            "ErrorRecord.details.redirectTarget",
            "ErrorRecord.details.windowMs",
            "ErrorRecord.details.withheld",
        }
        cases = {}
        for name, schema in self.output_schemas().items():
            if name in TOOL_INPUTS or name in RESOURCE_INPUTS:
                for path, field in answer_fields(schema):
                    if field in checked:
                        cases.setdefault(field, (name, path, "internal_error"))
        self.assertSetEqual(set(cases), checked)
        for field, (name, path, code) in sorted((cases | REVIEWED_OWNERS).items()):
            with self.subTest(field=field, tool=name):
                self.assert_field_error(name, path, _broken_answer(path), code)

    def concept_answer(self):
        self.evs.concepts["C1"] = concept("C1", active=True)
        failed, answer = self.call("get_concept", **CONCEPT)
        self.assertFalse(failed, answer)
        return answer

    def test_concept_missing_name_and_active_blames_the_source(self):
        answer = self.concept_answer()
        del answer["name"], answer["active"]

        error = self.inject_tool("get_concept", answer)
        self.assertEqual(error["code"], "upstream_unavailable")

    def test_missing_or_wrong_typed_provenance_envelope_blames_the_server(self):
        answer = self.concept_answer()
        del answer["provenance"]
        path = ("provenance",)
        for broken in (answer, answer | {"provenance": 7}):
            with self.subTest(path=path, present="provenance" in broken):
                self.assert_field_error("get_concept", path, broken, "internal_error")
