import json
import re
from copy import deepcopy
from dataclasses import replace
from itertools import product
from pathlib import Path
from typing import get_args

from index_cases import no_hits
from jsonschema import Draft202012Validator

from fakes import concept, release
from nci_sip_mcp.config import BASE_URL_VARIABLES
from nci_sip_mcp.errors import ErrorCode, PlatformError, serialise
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.registry import ToolSpec, invoke
from nci_sip_mcp.validation import PROFILES, RELEASE_CHANNELS, UPSTREAM_MODES
from test_server import ServerFixture, pinned

RECORDED = Path(__file__).parents[1] / "acceptance/fixtures/recorded"
PROVENANCE_IDENTITY_FIELDS = {"source", "servedBy", "release", "correlationId"}


def recorded(name):
    return json.loads((RECORDED / f"{name}.json").read_text())["response"]["body"]


def provenance_schemas(schema):
    """The published schema nodes that describe a provenance record."""
    found, pending = [], [schema]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            properties = current.get("properties", {})
            if PROVENANCE_IDENTITY_FIELDS | {"retrievedAt"} <= set(properties):
                found.append(current)
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return found


class SchemaTest(ServerFixture):
    def test_truncation_schema_rejects_unknown_bounds_and_fields_on_complete_results(self):
        validator = self.validators()["get_concept_hierarchy"]
        complete = {"nodes": [], "truncation": {"occurred": False}}
        validator.validate(complete)
        invalid = dict(complete, truncation={"occurred": False, "bound": "nodes"})
        self.assertFalse(validator.is_valid(invalid))
        invalid["truncation"] = {
            "occurred": True,
            "bound": "typo",
            "limit": 1,
            "reached": 1,
            "omitted": 1,
            "exact": False,
        }
        self.assertFalse(validator.is_valid(invalid))

    def validators(self):
        listing = self.session(lambda client: client.list_tools())
        return {tool.name: Draft202012Validator(tool.output_schema) for tool in listing.tools}

    def result(self, name, **arguments):
        if name in {
            "get_concept",
            "search_concepts",
            "get_concept_hierarchy",
            "get_concept_neighborhood",
        }:
            arguments = pinned(**arguments)
        result = self.session(lambda client: client.call_tool(name, arguments))
        self.assertEqual(result.structured_content, json.loads(result.content[0].text))
        return result.structured_content

    def test_mapset_entry_schema_requires_release_less_provenance_and_allows_evs_fields(self):
        validator = self.validators()["list_mapset_entries"]
        page = {"mapsetCode": "NCIt_to_ChEBI_Mapping", "mapsetVersion": "June2026"}
        entry = {"evsSpecific": {"flag": True}}
        provenance = {
            "source": "evs_rest",
            "servedBy": "fixture",
            "retrievedAt": "2026-12-21T00:00:00Z",
            "correlationId": "mapsets",
        }

        validator.validate(page | {"entries": [entry | {"provenance": provenance}]})
        self.assertFalse(
            validator.is_valid(page | {"entries": [entry]}),
            "The advertised mapset entry schema must require provenance",
        )
        self.assertFalse(validator.is_valid(page | {"entries": [entry | {"provenance": {}}]}))

    def test_published_live_concept_schemas_require_retrieval_time_except_search(self):
        """Given callers rely on the published MCP output schemas,
        When they inspect live concept results and indexed search results,
        Then only indexed-search concept provenance may omit retrievedAt.

        A regression could make live result timestamps optional by reusing the indexed concept
        shape. Existing schema checks validate examples but do not require this field for these
        three live tools; this exercises the real Client.list_tools output-schema interface.
        """
        validators = self.validators()
        for name in (
            "get_concept",
            "get_concepts",
            "get_concept_for_permissible_value",
        ):
            with self.subTest(tool=name):
                provenance = provenance_schemas(validators[name].schema)
                self.assertTrue(provenance, f"{name} publishes no provenance schema")
                for record in provenance:
                    self.assertIn("retrievedAt", record.get("required", []), record)

        search_provenance = provenance_schemas(validators["search_concepts"].schema)
        self.assertTrue(search_provenance, "search_concepts publishes no provenance schema")
        self.assertTrue(
            any("retrievedAt" in record.get("required", []) for record in search_provenance),
            "search-level provenance must still require its retrieval time",
        )
        self.assertTrue(
            any("retrievedAt" not in record.get("required", []) for record in search_provenance),
            "indexed search concept provenance must permit an omitted stored retrieval time",
        )

    def test_search_schema_requires_retrieval_time_for_live_hits_but_not_warned_index_hits(self):
        """Given callers validate search results against the published MCP schema,
        When an indexed hit carries a warning but has no stored retrievedAt,
        Then it is accepted while an otherwise-identical live EVS hit is rejected.

        A regression that makes retrievedAt optional for every search hit would accept the live
        hit too. The existing schema-shape check only requires retrievedAt in some provenance
        nodes; it does not exercise this distinction at the Client.list_tools boundary.
        """
        validator = self.validators()["search_concepts"]
        indexed_hit = {
            "concept": {
                "code": "C3262",
                "terminology": "ncit",
                "name": "Neoplasm",
                "active": True,
                "warning": "Stored retrieval time was invalid",
                "provenance": {
                    "source": "evs_index",
                    "servedBy": "index",
                    "correlationId": "search-call",
                    "release": {"terminology": "ncit", "identifier": "26.06e"},
                },
            }
        }
        indexed_response = {"results": [indexed_hit], "totalKnown": 1}
        validator.validate(indexed_response)

        live_hit = deepcopy(indexed_hit)
        live_hit["concept"]["provenance"]["source"] = "evs_rest"
        live_hit["concept"]["provenance"]["servedBy"] = "live"
        live_response = {"results": [live_hit], "totalKnown": 1}
        self.assertFalse(
            validator.is_valid(live_response),
            "search_concepts must require retrievedAt for a live EVS hit",
        )

    def test_every_field_of_a_concept_answer_is_named_by_its_output_schema(self):
        self.evs.concepts = {
            "C1": concept("C1", active=True, children=[{"code": "C2"}], leaf=False),
            "C2": concept("C2", active=True, leaf=True),
        }
        validators = self.validators()
        for name, arguments, items in (
            ("get_concept", {"code": "C2"}, None),
            ("resolve_retired_code", {"code": "C2"}, None),
            ("get_concept_hierarchy", {"code": "C1", "direction": "child"}, "nodes"),
            ("get_concept_neighborhood", {"code": "C1", "kinds": ["child"]}, "nodes"),
        ):
            with self.subTest(tool=name):
                result = self.result(name, **pinned(**arguments))
                self.assertNotIn("error", result)
                schema = validators[name].schema
                shapes = [
                    schema["$defs"][shape["$ref"].rsplit("/", 1)[1]] for shape in schema["anyOf"]
                ]
                named = {field for shape in shapes for field in shape["properties"]}
                self.assertLessEqual(set(result), named)
                for node in result[items] if items else []:
                    self.assertLessEqual(set(node), set(schema["$defs"]["Node"]["properties"]))

    def tools(self):
        listing = self.session(lambda client: client.list_tools())
        return {tool.name: tool for tool in listing.tools}

    def example(self, tool, parameter):
        text = self.tools()[tool].input_schema["properties"][parameter]["description"]
        return re.search(r"for example (\w+)", text)[1]

    def test_the_examples_of_a_permissible_value_lookup_belong_together(self):
        tool = "get_concept_for_permissible_value"
        element = recorded(f"cadsr/data-element-{self.example(tool, 'dataElementId')}")
        values = element["DataElement"]["ValueDomain"].get("PermissibleValues") or []

        self.assertIn(self.example(tool, "value"), [row["value"] for row in values])

    def test_the_example_form_id_is_that_of_a_form(self):
        forms = {path.stem for path in (RECORDED / "cadsr").glob("form-[0-9]*.json")}
        self.assertIn(f"form-{self.example('get_form', 'publicId')}", forms)

    def test_no_tool_names_an_ncit_release_that_evs_no_longer_lists(self):
        listed = {r["version"] for r in recorded("evs/terminologies") if r["terminology"] == "ncit"}
        for name, tool in self.tools().items():
            with self.subTest(tool=name):
                named = re.findall(r"\b\d\d\.\d\d[a-z]\b", tool.model_dump_json())
                self.assertLessEqual(set(named), listed)

    def test_typeahead_says_that_a_name_need_not_start_with_the_text(self):
        names = [row["name"] for row in recorded("evs/search-starts-with")["concepts"]]
        self.assertTrue([name for name in names if not name.casefold().startswith("ewing")])

        mode = self.tools()["search_concepts"].input_schema["properties"]["mode"]
        self.assertIn("typeahead (EVS prefix matches; the name of a result", mode["description"])
        self.assertIn("need not start with the text", mode["description"])

    def test_the_lexical_match_and_its_markup_are_described(self):
        rows = recorded("evs/search-contains")["concepts"]
        self.assertTrue(all("<em>" in row["highlight"] for row in rows))

        description = " ".join(self.tools()["search_concepts"].description.split())
        self.assertIn("Lexical matchedOn is the EVS highlight", description)
        self.assertIn("<em>", description)

    def test_every_schema_is_valid_and_rejects_malformed_errors(self):
        validators = self.validators()
        self.assertEqual(len(validators), 30)
        for name, validator in validators.items():
            with self.subTest(tool=name):
                validator.check_schema(validator.schema)
                self.assertFalse(validator.is_valid({}))
                self.assertFalse(validator.is_valid({"error": {"message": "missing code"}}))
                self.assertFalse(
                    validator.is_valid(
                        {"error": {"code": "unknown", "message": "retry", "correlationId": "call"}}
                    )
                )
                for code in get_args(ErrorCode):
                    validator.validate(serialise(PlatformError(code, "Retry", reason="test")))

    def test_current_success_shapes_validate_without_rewriting_fields(self):
        invoke(self.context, "index_codes", ["C3262", "C4741"])
        calls = {
            "get_concept": {"code": "C3262"},
            "search_concepts": {"query": "Neoplasm", "limit": 1, "mode": "semantic"},
            "get_concept_neighborhood": {"code": "C3262", "maxNodes": 1, "depth": 1},
            "get_concept_hierarchy": {"code": "C3262", "direction": "child"},
            "resolve_release": {"terminology": "ncit"},
            "list_terminologies": {},
            "list_mapsets": {},
        }
        validators = self.validators()
        for name, arguments in calls.items():
            with self.subTest(tool=name):
                data = self.result(name, **arguments)
                validators[name].validate(data)
                self.assertNotIn("result", data)
                broken = dict(data)
                broken.pop(next(iter(data)))
                self.assertFalse(validators[name].is_valid(broken))

    def test_lookup_schema_checks_nested_types_and_preserves_upstream_fields(self):
        self.evs.concepts["C3262"]["definitions"] = [{"definition": "A definition"}]
        data = self.result("get_concept", code="C3262")
        validator = self.validators()["get_concept"]
        validator.validate(data)
        self.assertEqual(data["provenance"]["upstream"]["version"], "26.06e")
        self.assertIn("sourceUri", data["provenance"])
        broken = deepcopy(data)
        broken["provenance"]["release"]["identifier"] = 42
        self.assertFalse(validator.is_valid(broken))
        broken = deepcopy(data)
        broken["code"] = 42
        self.assertFalse(validator.is_valid(broken))
        for field in ("source", "servedBy"):
            with self.subTest(field=field):
                broken = deepcopy(data)
                broken["provenance"][field] = "typo"
                self.assertFalse(validator.is_valid(broken))

    def test_release_schema_rejects_an_unknown_channel(self):
        data = self.result("resolve_release", terminology="ncit")
        validator = self.validators()["resolve_release"]
        validator.validate(data)
        data["channel"] = "typo"
        self.assertFalse(validator.is_valid(data))

    def test_empty_search_and_concept_optional_fields_validate(self):
        invoke(self.context, "index_codes", ["C3262"])
        validators = self.validators()
        with no_hits():
            empty = self.result("search_concepts", query="zzzzzz", mode="semantic")
        validators["search_concepts"].validate(empty)
        self.assertEqual(empty["results"], [])
        self.assertIn("provenance", empty)
        self.evs.concepts["C3262"].pop("conceptStatus", None)
        concept = self.result("get_concept", code="C3262", include=["synonyms"])
        validators["get_concept"].validate(concept)
        self.assertNotIn("status", concept)
        self.assertEqual(concept["synonyms"], [])

    def test_discovery_errors_are_top_level_and_have_no_success_fields(self):
        self.evs.errors["get_terminologies"] = UpstreamUnavailableError("offline")
        self.evs.errors["get_api_version"] = UpstreamUnavailableError("offline")
        data = self.result("resolve_release", terminology="ncit")
        validator = self.validators()["resolve_release"]
        validator.validate(data)
        self.assertNotIn("provenance", data)
        self.assertEqual(set(data), {"error"})
        self.assertEqual(data["error"]["code"], "upstream_unavailable")
        broken = deepcopy(data)
        broken["error"]["code"] = "unknown"
        self.assertFalse(validator.is_valid(broken))

    def test_recursive_kind_truncation_and_node_types_are_checked(self):
        data = self.result("get_concept_neighborhood", code="C3262", maxNodes=1)
        validator = self.validators()["get_concept_neighborhood"]
        validator.validate(data)
        self.assertTrue(data["truncation"]["occurred"])
        self.assertIn("perKind", data["truncation"])
        broken = deepcopy(data)
        first = next(iter(broken["truncation"]["perKind"].values()))
        first["omitted"] = "not a count"
        self.assertFalse(validator.is_valid(broken))
        broken = deepcopy(data)
        broken["nodes"][0]["provenance"]["depth"] = "zero"
        self.assertFalse(validator.is_valid(broken))

    def test_real_error_results_validate(self):
        calls = {
            "get_concept": {"code": "bad"},
            "search_concepts": {"query": "", "mode": "semantic"},
            "get_concept_neighborhood": {"code": "C3262", "kinds": []},
        }
        validators = self.validators()
        for name, arguments in calls.items():
            with self.subTest(tool=name):
                data = self.result(name, **arguments)
                validators[name].validate(data)
                self.assertEqual(data["error"]["code"], "invalid_request")

    def test_error_record_requires_all_shared_fields(self):
        valid = serialise(PlatformError("not_found", "Use an existing code"))
        for name, validator in self.validators().items():
            validator.validate(valid)
            for field in ("code", "message", "correlationId"):
                with self.subTest(tool=name, field=field):
                    broken = deepcopy(valid)
                    del broken["error"][field]
                    self.assertFalse(validator.is_valid(broken))

    def test_occurred_truncation_requires_its_bound_and_counts(self):
        data = self.result("get_concept_neighborhood", code="C3262", maxNodes=1)
        validator = self.validators()["get_concept_neighborhood"]
        self.assertTrue(data["truncation"]["occurred"])
        for field in ("bound", "limit", "reached", "omitted", "exact"):
            with self.subTest(field=field):
                broken = deepcopy(data)
                del broken["truncation"][field]
                self.assertFalse(validator.is_valid(broken))

    def listing_bytes(self):
        listing = self.session(lambda client: client.list_tools())
        return json.dumps(
            [tool.model_dump(by_alias=True) for tool in listing.tools], sort_keys=True
        )

    def test_schema_surface_is_static_in_every_configuration(self):
        before = {}
        for profile in PROFILES:
            self.settings = replace(self.settings, profile=profile)
            before[profile] = self.listing_bytes()
        urls = dict.fromkeys(BASE_URL_VARIABLES, "https://fixture.test")
        for profile, channel, mode in product(PROFILES, RELEASE_CHANNELS, UPSTREAM_MODES):
            with self.subTest(profile=profile, channel=channel, mode=mode):
                self.settings = replace(
                    self.settings,
                    profile=profile,
                    release_channel=channel,
                    upstream_mode=mode,
                    **urls,
                )
                self.evs.release = release("99.01a", channel=channel)
                self.assertEqual(self.listing_bytes(), before[profile])

    def test_schema_surface_is_static_after_calls_and_upstream_failure(self):
        before = self.listing_bytes()
        self.result("get_concept", code="C3262")
        self.assertEqual(self.listing_bytes(), before)
        self.evs.errors["get_concept"] = UpstreamUnavailableError("offline")
        self.result("get_concept", code="C3262")
        self.assertEqual(self.listing_bytes(), before)

    def test_descriptions_have_no_unfinished_text_or_unsupported_search_values(self):
        listing = self.session(lambda client: client.list_tools())
        text = json.dumps([tool.model_dump(by_alias=True) for tool in listing.tools])
        self.assertIsNone(re.search(r"\b(TODO|FIXME|XXX|TBD|HACK|placeholder|debug)\b", text, re.I))
        search = next(tool for tool in listing.tools if tool.name == "search_concepts")
        modes = search.input_schema["properties"]["mode"]["enum"]
        self.assertEqual(set(modes), {"lexical", "typeahead", "semantic", "hybrid"})
        for unsupported in ("lucene", "regex", "contains"):
            with self.subTest(mode=unsupported):
                self.assertNotIn(f"`{unsupported}`", search.description)
                response = self.session(
                    lambda client, mode=unsupported: client.call_tool(
                        "search_concepts", pinned(query="term", mode=mode)
                    )
                )
                self.assertTrue(response.is_error)

    def test_missing_output_declaration_fails_at_registration(self):
        def undeclared(context):
            return {"anything": True}

        with self.assertRaisesRegex(TypeError, "output"):
            ToolSpec(handler=undeclared, group="evs", resolution=False)
