import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stderr
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from email.message import Message
from importlib import metadata
from io import BytesIO, StringIO
from itertools import count
from pathlib import Path
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import anyio
import yaml
from jsonschema import Draft202012Validator
from mcp.client import Client
from mcp.server.session import ServerSession
from mcp.shared.exceptions import MCPError

from fakes import (
    NCIT,
    FakeEVS,
    FakeIndex,
    FakeSSIS,
    MCPSessionTestCase,
    Reply,
    ServerTestCase,
    captured,
    cde_row,
    concept,
    element,
    gdc_map,
    records,
    release,
    terminology_row,
    vm_row,
)
from nci_sip_mcp import indexing
from nci_sip_mcp.admission import Admission, Slot
from nci_sip_mcp.audit import JsonFormatter, compact, hashed
from nci_sip_mcp.cadsr import CaDSRClient
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context, HashingEmbeddingProvider
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.http_client import UpstreamTooLargeError, UpstreamUnavailableError
from nci_sip_mcp.index_adapter import STORE_NAME
from nci_sip_mcp.permissions import Authority, Principal
from nci_sip_mcp.registry import OPERATIONS, invoke
from nci_sip_mcp.server import INSTRUCTIONS, create_mcp
from nci_sip_mcp.traffic_identity import product_user_agent
from nci_sip_mcp.validation import MAX_QUERY_TEXT
from test_docs import QUICKSTART, bullet_names, section
from test_traversal import complete_graph

NEOPLASM = concept(
    "C3262",
    "Neoplasm",
    active=True,
    parents=[{"code": "C2991", "name": "Disease or Disorder"}],
    children=[{"code": "C4741", "name": "Neoplasm by Morphology"}],
    roles=[{"type": "Disease_Has_Abnormal_Cell", "relatedCode": "C12922", "relatedName": "Cell"}],
    inverseRoles=[
        {"type": "Gene_Associated_With_Disease", "relatedCode": "C16612", "relatedName": "Gene"}
    ],
    associations=[
        {"type": "Concept_In_Subset", "relatedCode": "C165258", "relatedName": "A Subset"}
    ],
)


MORPHOLOGY = concept("C4741", "Neoplasm by Morphology", active=True)


TOOLS = yaml.safe_load((Path(__file__).parents[1] / "spec/tools.yaml").read_text())


def _specified(spec):
    """What the specification says one tool's input schema states, as (argument, keyword): value.

    Forms (pattern), refusal limits (maxItems), defaults (a bound's, else its own), closed
    sets (values) and the maximum of each bound, which the argument's description states. A
    form keyed by terminology (the NCIt code form) is deliberately not served, since a schema
    cannot say which terminology a value belongs to; a closed set states the form of its
    argument by its members."""

    closed = spec.get("values", {})
    return (
        {(a, "pattern"): form for a, form in _forms(spec).items() if a not in closed}
        | {(a, "maxItems"): limit for a, limit in spec.get("lists", {}).items()}
        | {(a, "default"): value for a, value in _defaults(spec).items()}
        | {(a, "values"): set(members) for a, members in closed.items()}
        | {(a, "maximum"): b["maximum"] for a, b in _maxima(spec).items()}
    )


def _maxima(spec):
    return {a: b for a, b in spec.get("bounds", {}).items() if "maximum" in b}


def _forms(spec):
    return {a: form for a, form in spec.get("patterns", {}).items() if isinstance(form, str)}


def _defaults(spec):
    bounded = {n: b["default"] for n, b in spec.get("bounds", {}).items() if "default" in b}
    return {**spec.get("defaults", {}), **bounded}


def _served_as(schema, key, expected):
    """What the input schema states for `key`, an (argument, keyword) of `_specified`."""

    argument, keyword = key
    if keyword == "values":
        return _served_values(schema, argument)
    parameter = schema["properties"][argument]
    if keyword == "maximum":
        return expected if str(expected) in parameter.get("description", "") else None
    found = [
        alternative[keyword] for alternative in _alternatives(parameter) if keyword in alternative
    ]
    return found[0] if found else None


def _names_all(line, names):
    """Whether `line` names every one of `names` as a whole word."""

    return all(re.search(rf"\b{re.escape(name)}\b", line) for name in names)


def _alternatives(schema):
    """The schema of a parameter and of the alternatives and items it is built from."""

    found = [schema]
    for inner in [*schema.get("anyOf", []), *([schema["items"]] if "items" in schema else [])]:
        found += _alternatives(inner)
    return found


def _served_values(schema, argument):
    """The values the schema closes `argument` to: enum or const, or the keys of its object."""

    values = set()
    for found in _alternatives(schema["properties"][argument]):
        values |= set(found.get("enum", ())) | ({found["const"]} if "const" in found else set())
        if "$ref" in found:
            values |= set(schema["$defs"][found["$ref"].rpartition("/")[2]]["properties"])
    return values


def pinned(**arguments):
    return {"terminology": "ncit", "release": "26.06e"} | arguments


def isolated_admission():
    # Each test owns its synthetic clock and process accounting; all its factories share it.
    return patch("nci_sip_mcp.server._admission", Admission())


@contextmanager
def sdk_diagnostics():
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("mcp.server.mcpserver.server")
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield stream
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


class HeldConcepts:
    """Stop real MCP concept workers before the fake EVS records their request."""

    def __init__(self, evs):
        self.started = asyncio.Queue()
        self.gates = [Event() for _ in range(12)]
        self.tasks = []
        self.loop = asyncio.get_running_loop()
        self.original = evs.get_concept
        self.indices = count()
        self.hold = patch.object(evs, "get_concept", side_effect=self._wait)

    def _wait(self, *args, **kwargs):
        index = next(self.indices)
        if index < len(self.gates):
            self.loop.call_soon_threadsafe(self.started.put_nowait, index)
            if not self.gates[index].wait(20):
                raise TimeoutError("held worker never released")
        return self.original(*args, **kwargs)

    async def __aenter__(self):
        self.hold.start()
        return self

    async def __aexit__(self, *_):
        for gate in self.gates:
            gate.set()
        try:
            await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 6)
        finally:
            self.hold.stop()

    def start(self, call):
        task = asyncio.create_task(call)
        self.tasks.append(task)
        return task

    async def entered(self):
        return await asyncio.wait_for(self.started.get(), 6)

    async def start_held(self, call):
        task = self.start(call)
        entered = asyncio.create_task(self.entered())
        try:
            done, _ = await asyncio.wait((task, entered), return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                raise AssertionError(f"Expected a held worker, got a response: {task.result()}")
            return task, entered.result()
        finally:
            entered.cancel()
            await asyncio.gather(entered, return_exceptions=True)


def _tool_guidance_references(name):
    direct = {
        "find_data_elements_for_concept": {"get_data_element"},
        "get_concept_hierarchy": {"resolve_retired_code"},
        "ground_value": {"get_data_element"},
        "search_concepts": {"get_concept", "get_concept_subsets", "expand_value_set"},
    }.get(name, set())
    resolvers = {"release": "resolve_release"}
    return direct | {
        tool
        for argument, tool in resolvers.items()
        if re.search(rf"\b{argument}\b", TOOLS[name]["inputs"])
    }


@patch("nci_sip_mcp.server.configure_logging")
class ServerStartupTest(unittest.TestCase):
    def test_missing_or_incompatible_mcp_package_is_explained(self, _):
        with (
            patch.dict(sys.modules, {"mcp.server.mcpserver": None}),
            self.assertRaises(RuntimeError) as raised,
        ):
            create_mcp(Settings())

        self.assertEqual(
            str(raised.exception),
            "The MCP server needs the 'server' extra, which installs mcp>=2,<3. "
            f"Import failed: {raised.exception.__cause__}; checkout setup: "
            "https://github.com/CBIIT/nci-sip-mcp/blob/main/CONTRIBUTING.md#set-up",
        )

    def test_sdk_session_without_the_connection_seam_fails_at_startup(self, _):
        def renamed(self, *args, **kwargs):
            self._link = None

        with (
            patch.object(ServerSession, "__init__", renamed),
            self.assertRaises(RuntimeError) as raised,
        ):
            create_mcp(Settings())

        version = metadata.version("mcp")
        self.assertEqual(
            str(raised.exception),
            f"mcp {version} no longer gives ServerSession a '_connection' attribute, "
            "which HTTP session identity depends on; install the mcp version in pdm.lock",
        )


class ServerLoggingTest(unittest.TestCase):
    def test_server_factory_applies_the_requested_diagnostic_level_and_json_format(self):
        script = """
import logging
import sys
from pathlib import Path
from nci_sip_mcp.config import Settings
from nci_sip_mcp.server import create_mcp
create_mcp(Settings(data_dir=Path(sys.argv[1]), log_level="DEBUG"))
logging.getLogger("operator").debug("startup-diagnostic-canary")
"""
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(  # noqa: S603 - fixed child script and owned fixture directory
                [sys.executable, "-c", script, directory],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        messages = [json.loads(line) for line in result.stderr.splitlines()]
        expected = hashlib.sha256(json.dumps("startup-diagnostic-canary").encode()).hexdigest()
        self.assertEqual(
            [
                (message["event"], message["level"])
                for message in messages
                if message["messageHash"] == expected
            ],
            [("diagnostic", "DEBUG")],
        )
        self.assertNotIn("startup-diagnostic-canary", result.stderr)


class ServerFixture(MCPSessionTestCase):
    def setUp(self):
        super().setUp()
        self.evs = complete_graph(FakeEVS(deepcopy([NEOPLASM, MORPHOLOGY])))
        self.context = Context(
            self.settings, evs=self.evs, embedding_provider=HashingEmbeddingProvider()
        )
        self.local_index = indexing.open_index(self.context)

    def call(self, tool, **arguments):
        if tool in {
            "get_concept",
            "get_concepts",
            "list_relationships",
            "resolve_retired_code",
            "get_concept_subsets",
            "expand_value_set",
            "get_concept_mappings",
            "search_concepts",
            "get_concept_hierarchy",
            "get_concept_neighborhood",
        }:
            arguments = pinned(**arguments)
        result = self.session(lambda client: client.call_tool(tool, arguments))
        return result.is_error, json.loads(result.content[0].text)

    def read(self, uri):
        async def interaction(client):
            # Caught inside the session: leaving it would wrap the error in a group.
            try:
                return await client.read_resource(uri)
            except MCPError as error:
                return error

        result = self.session(interaction)
        if isinstance(result, MCPError):
            raise result
        self.assertEqual(result.contents[0].mime_type, "application/json")
        return json.loads(result.contents[0].text)


class ConceptStageTest(ServerFixture):
    def test_semantic_type_request_uses_live_deprecation_without_exposing_properties(self):
        """Given EVS has an active DEFAULT concept with a live deprecation property and P106,
        when MCP get_concept and get_concepts request semanticType, then both report retired,
        preserve source fields, return the semantic type without properties, and select properties
        upstream. Regression: deriving stage only when properties are caller-selected loses the
        live retirement signal. Coverage gap: neither MCP entry point covered this combination.
        Interface: public MCP calls backed by include-aware FakeEVS.
        """
        code = "C900010"
        self.evs.concepts = {
            code: concept(
                code,
                active=True,
                conceptStatus="DEFAULT",
                properties=[
                    {"code": "owl:deprecated", "type": "deprecated", "value": "true"},
                    {"code": "P106", "type": "Semantic_Type", "value": "Kind"},
                ],
            ),
        }
        requests = (
            ("get_concept", {"code": code, "include": ["semanticType"]}),
            ("get_concepts", {"codes": [code], "include": ["semanticType"]}),
        )

        for tool, arguments in requests:
            with self.subTest(tool=tool):
                failed, result = self.call(tool, **arguments)

                self.assertFalse(failed, result)
                row = result if tool == "get_concept" else result["concepts"][0]
                self.assertIs(row["active"], True)
                self.assertEqual(row["status"], "DEFAULT")
                self.assertEqual(row["semanticType"], ["Kind"])
                self.assertNotIn("properties", row)
                self.assertEqual(row.get("stage"), "retired")

        self.assertEqual(self.evs.includes, ["minimal,properties", "minimal,properties"])

    def test_live_deprecation_property_marks_concept_retired_without_changing_source_fields(self):
        """Given live EVS includes owl:deprecated=true on an active DEFAULT concept,
        when MCP get_concept requests properties, then stage is retired while active, status,
        and the property remain unchanged. Regression: deriving stage only from status/active
        misses this EVS retirement signal. Coverage gap: no caller-boundary test covered this
        live property. Interface: public MCP get_concept backed by include-aware FakeEVS.
        """
        deprecated = [{"code": "owl:deprecated", "type": "deprecated", "value": "true"}]
        self.evs.concepts = {
            "C900008": concept(
                "C900008", active=True, conceptStatus="DEFAULT", properties=deprecated
            ),
        }

        failed, result = self.call("get_concept", code="C900008", include=["properties"])

        self.assertFalse(failed, result)
        self.assertEqual(result.get("stage"), "retired")
        self.assertIs(result["active"], True)
        self.assertEqual(result["status"], "DEFAULT")
        self.assertEqual(result["properties"], deprecated)
        self.assertNotIn("warning", result)
        self.assertEqual(self.evs.calls, [("get_concept", "ncit_26.06e", "C900008")])
        self.assertEqual(self.evs.includes, ["minimal,properties"])

    def test_missing_live_properties_fall_back_to_status_and_active_without_an_extra_read(self):
        """Given live EVS omits properties for an active DEFAULT concept,
        when MCP get_concept requests properties, then stage falls back to active, source fields
        stay unchanged, and no warning or second EVS read is added. Regression: attempting to
        rediscover an absent property could add reads or a false warning. Coverage gap: no
        caller-boundary control exercised absent properties with properties requested.
        Interface: public MCP get_concept backed by include-aware FakeEVS.
        """
        self.evs.concepts = {
            "C900009": concept("C900009", active=True, conceptStatus="DEFAULT"),
        }

        failed, result = self.call("get_concept", code="C900009", include=["properties"])

        self.assertFalse(failed, result)
        self.assertEqual(result.get("stage"), "active")
        self.assertIs(result["active"], True)
        self.assertEqual(result["status"], "DEFAULT")
        self.assertEqual(result["properties"], [])
        self.assertNotIn("warning", result)
        self.assertEqual(self.evs.calls, [("get_concept", "ncit_26.06e", "C900009")])
        self.assertEqual(self.evs.includes, ["minimal,properties"])

    def test_recorded_live_obsolete_concept_keeps_active_and_reports_obsolete_stage(self):
        """Given recorded EVS marks an active concept obsolete,
        when MCP get_concept reads fixture C65159 from 26.09d, then it reports obsolete
        without changing active/status. Regression: deriving stage only from active would
        report active. Coverage gap: this recorded live payload had no stage assertion.
        Interface: public MCP get_concept backed by the checked-in EVS recording.
        """
        recorded = json.loads(
            (
                Path(__file__).parents[1] / "acceptance/fixtures/recorded/evs/concepts/C65159.json"
            ).read_text()
        )["response"]["body"]
        self.evs.concepts = {recorded["code"]: recorded}

        failed, result = self.call("get_concept", code="C65159", release="26.09d")

        self.assertFalse(failed, result)
        self.assertEqual(result.get("stage"), "obsolete")
        self.assertIs(result["active"], True)
        self.assertEqual(result["status"], "Obsolete_Concept")
        self.assertEqual(self.evs.calls, [("get_concept", "ncit_26.09d", "C65159")])

    def test_live_inactive_marker_yields_to_obsolete_and_deprecated_statuses(self):
        """Given inactive EVS concepts with status exceptions,
        when MCP get_concept reads them, then Obsolete/Deprecated statuses beat active=false
        and the supplied active/status fields remain unchanged. Regression: treating every
        active=false record as retired would misclassify both exceptions. Coverage gap: no
        caller-boundary assertion covered live status precedence. Interface: public MCP
        get_concept results backed by FakeEVS.
        """
        self.evs.concepts = {
            "C900001": concept("C900001", active=False, conceptStatus="Obsolete_Concept"),
            "C900002": concept("C900002", active=False, conceptStatus="Deprecated_Concept"),
            "C900003": concept("C900003", active=False),
        }

        results = {
            code: self.call("get_concept", code=code)[1]
            for code in ("C900001", "C900002", "C900003")
        }

        self.assertEqual(
            {code: row.get("stage") for code, row in results.items()},
            {"C900001": "obsolete", "C900002": "deprecated", "C900003": "retired"},
        )
        self.assertTrue(all(row["active"] is False for row in results.values()))
        self.assertEqual(results["C900001"]["status"], "Obsolete_Concept")
        self.assertEqual(results["C900002"]["status"], "Deprecated_Concept")
        self.assertNotIn("status", results["C900003"])
        self.assertEqual(len(self.evs.calls), 3)
        self.assertEqual({call[0] for call in self.evs.calls}, {"get_concept"})

    def test_missing_and_unrecognized_live_statuses_fall_back_to_active_without_warning(self):
        """Given EVS has missing, unknown, Header_Concept, or Provisional_Concept status,
        when MCP get_concept returns it, then stage is active, supplied status is unchanged,
        and no warning is added. Regression: treating unrecognized statuses as errors would
        omit valid records. Coverage gap: no caller-boundary table covered these fallbacks.
        Interface: public MCP get_concept results backed by FakeEVS.
        """
        self.evs.concepts = {
            "C900004": concept("C900004", active=True),
            "C900005": concept("C900005", active=True, conceptStatus="Local_Review"),
            "C900006": concept("C900006", active=True, conceptStatus="Header_Concept"),
            "C900007": concept("C900007", active=True, conceptStatus="Provisional_Concept"),
        }

        rows = [self.call("get_concept", code=code)[1] for code in self.evs.concepts]

        self.assertEqual([row.get("stage") for row in rows], ["active"] * 4)
        self.assertNotIn("status", rows[0])
        self.assertEqual(rows[1]["status"], "Local_Review")
        self.assertNotIn("warning", rows[1])
        self.assertEqual(rows[2]["status"], "Header_Concept")
        self.assertEqual(rows[3]["status"], "Provisional_Concept")

    def test_unknown_non_ncit_status_gets_active_stage_without_extra_reads(self):
        """Given a non-NCIt live concept has an unknown status,
        when MCP get_concept returns it, then stage is active and its fields are unchanged.
        Regression: rejecting an unfamiliar status would discard a valid upstream result.
        Coverage gap: no caller-boundary check covered unknown-status fallback on the live
        path for another terminology. Interface: public MCP get_concept result backed by FakeEVS.
        """
        self.evs.concepts = {
            "X1": concept("X1", terminology="other", active=True, conceptStatus="Local_Review"),
        }

        failed, result = self.call("get_concept", terminology="other", code="X1")

        self.assertFalse(failed, result)
        self.assertEqual(result.get("stage"), "active")
        self.assertIs(result["active"], True)
        self.assertEqual(result["status"], "Local_Review")
        self.assertNotIn("warning", result)
        self.assertEqual(
            self.evs.calls,
            [("get_concept", "other_26.06e", "X1")],
        )


class SuppliedClientTest(ServerFixture):
    def test_a_supplied_client_that_evaluates_false_still_answers(self):
        class EmptyLookingEVS(FakeEVS):
            def __bool__(self):
                return False

        evs = EmptyLookingEVS(deepcopy([NEOPLASM]))
        self.context = Context(
            self.settings, evs=evs, embedding_provider=HashingEmbeddingProvider()
        )
        with patch("nci_sip_mcp.http_client._open", side_effect=URLError("configured")) as opened:
            is_error, result = self.call("get_concept", code="C3262")

        self.assertEqual((is_error, result.get("code")), (False, "C3262"), result)
        self.assertTrue(evs.calls)
        self.assertEqual(opened.call_args_list, [])

    def test_supplied_cadsr_shared_si_and_index_clients_that_evaluate_false_are_kept(self):
        def false_valued(kind):
            return type(f"EmptyLooking{kind.__name__}", (kind,), {"__bool__": lambda _: False})

        manifest = self.context.index.get_active_manifest()
        supplied = {
            "cadsr": false_valued(CaDSRClient)(self.settings, user_agent=product_user_agent()),
            "ssis": false_valued(FakeSSIS)(self.settings),
            "index": false_valued(FakeIndex)(manifest, []),
        }
        for name, client in supplied.items():
            with self.subTest(client=name):
                context = Context(
                    self.settings,
                    evs=self.evs,
                    embedding_provider=HashingEmbeddingProvider(),
                    **{name: client},
                )
                self.assertIs(getattr(context, name), client)


class CompactToolTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(isolated_admission())
        with patch.dict(os.environ, {"NCI_SIP_MCP_TOOL_MODE": "compact"}, clear=True):
            self.settings = replace(Settings.from_env(), data_dir=self.settings.data_dir)

    def test_the_search_tool_schema_refuses_unknown_arguments(self):
        async def listed(client):
            return await client.list_tools()

        search = next(tool for tool in self.session(listed).tools if tool.name == "search_tools")
        self.assertIs(search.input_schema["additionalProperties"], False)

    def test_only_dispatch_is_listed_and_native_calls_are_platform_errors(self):
        async def interact(client):
            return await client.list_tools(), await client.call_tool(
                "get_concept", pinned(code="C3262")
            )

        listing, refused = self.session(interact)
        self.assertEqual({tool.name for tool in listing.tools}, {"call_tool", "search_tools"})
        self.assertTrue(refused.is_error)
        self.assertEqual(refused.structured_content["error"]["code"], "invalid_request")
        self.assertEqual(self.evs.calls, [])
        wrapper = next(tool for tool in listing.tools if tool.name == "call_tool")
        schema = Draft202012Validator(wrapper.output_schema)
        self.assertTrue(schema.is_valid(refused.structured_content))
        self.assertFalse(schema.is_valid({"error": {"code": "not_a_platform_code"}}))

    def test_search_ranks_the_exact_name_and_returns_the_original_schemas(self):
        async def interact(client):
            query = {"query": "get_concept"}
            summary = await client.call_tool("search_tools", query)
            detail = await client.call_tool("search_tools", query | {"detail": "schema"})
            return summary, detail

        summary, detail = self.session(interact)
        self.assertFalse(summary.is_error, summary.content)
        self.assertFalse(detail.is_error, detail.content)
        found = summary.structured_content
        self.assertEqual(found["results"][0]["name"], "get_concept")
        self.assertEqual(len(found["results"]), 5)
        self.assertTrue(found["truncated"])
        self.assertEqual((summary.meta["ttlMs"], summary.meta["cacheScope"]), (0, "private"))
        self.settings = replace(self.settings, mcp_tool_mode="typed")
        listing = self.session(lambda client: client.list_tools())
        target = next(tool for tool in listing.tools if tool.name == "get_concept")
        (row,) = detail.structured_content["results"]
        self.assertEqual(row["inputSchema"], target.input_schema)
        self.assertEqual(row["outputSchema"], target.output_schema)
        self.assertEqual(self.evs.calls, [])

    def test_published_search_schema_requires_a_summary_or_both_schemas(self):
        listing = self.session(lambda client: client.list_tools())
        search = next(tool for tool in listing.tools if tool.name == "search_tools")
        validator = Draft202012Validator(search.output_schema)
        identity = {"name": "get_concept", "title": "Concept details", "group": "evs"}
        summary = {"summary": "Read a concept"}
        inputs = {"inputSchema": {"type": "object"}}
        outputs = {"outputSchema": {"type": "object"}}
        cases = (
            ({}, False),
            (inputs, False),
            (outputs, False),
            (summary | inputs, False),
            (summary | outputs, False),
            (summary | inputs | outputs, False),
            (summary, True),
            (inputs | outputs, True),
        )
        for fields, valid in cases:
            with self.subTest(fields=tuple(fields)):
                result = {"results": [identity | fields], "truncated": False}
                self.assertIs(validator.is_valid(result), valid)

    def test_search_refuses_invalid_queries_and_oversized_schemas_without_partial_results(self):
        async def interact(client):
            invalid = [
                await client.call_tool("search_tools", arguments)
                for arguments in (None, {"query": "  "}, {"query": "x" * 129})
            ]
            with patch("nci_sip_mcp.tool_search.MAX_TOOL_SEARCH_SCHEMA_BYTES", 1):
                oversized = await client.call_tool(
                    "search_tools", {"query": "get_concept", "detail": "schema"}
                )
            return invalid, oversized

        with captured() as stream:
            invalid, oversized = self.session(interact)
        self.assertEqual(
            [row["tool"] for row in records(stream, "call_failed")], ["search_tools"] * 4
        )
        for result in invalid:
            error = result.structured_content["error"]
            self.assertEqual(
                (error["code"], error["details"]["parameter"]), ("invalid_request", "query")
            )
        self.assertEqual(set(oversized.structured_content), {"error"})
        self.assertEqual(oversized.structured_content["error"]["code"], "bound_exceeded")
        self.assertEqual(self.evs.calls, [])

    def test_an_unusable_search_answer_is_one_error_record(self):
        with (
            patch(
                "nci_sip_mcp.tool_search._summaries", return_value={"results": [], "truncated": 7}
            ),
            captured() as stream,
        ):
            result = self.session(
                lambda client: client.call_tool(
                    "search_tools", {"query": "concept"}, meta={"correlationId": "search-1"}
                )
            )
        self.assertTrue(result.is_error)
        self.assertIsNotNone(result.structured_content, result.content)
        self.assertEqual(json.loads(result.content[0].text), result.structured_content)
        error = result.structured_content["error"]
        message = (
            "The server built an unusable value for truncated. "
            "Report the field to the service operator."
        )
        self.assertEqual(
            (error["code"], error["message"], error["correlationId"]),
            ("internal_error", message, "search-1"),
        )
        for event in ("call_completed", "call_failed"):
            (record,) = records(stream, event)
            self.assertEqual(
                (record["tool"], record["responseCode"], record["correlationId"]),
                ("search_tools", "internal_error", "search-1"),
            )

    def test_a_search_row_mixing_summary_and_schema_is_an_error_record(self):
        row = {"name": "get_concept", "title": "Concept details", "group": "evs"}
        mixed = row | {"summary": "Read a concept", "inputSchema": {"type": "object"}}
        with patch(
            "nci_sip_mcp.tool_search._summaries",
            return_value={"results": [mixed], "truncated": False},
        ):
            result = self.session(
                lambda client: client.call_tool("search_tools", {"query": "concept"})
            )
        self.assertTrue(result.is_error)
        error = result.structured_content["error"]
        self.assertEqual(
            (error["code"], error["message"]),
            (
                "internal_error",
                "The server built an unusable value for results.0.inputSchema. "
                + "Report the field to the service operator.",
            ),
        )

    def test_search_spends_one_admission(self):
        async def interact(client):
            single = await client.call_tool("search_tools", {"query": "concept"})
            repeated = await client.call_tool("search_tools", {"query": "concept"})
            limited = await client.call_tool("search_tools", {"query": "concept"})
            return single, repeated, limited

        self.settings = replace(self.settings, tool_starts_per_second=2)
        with patch.object(time, "monotonic_ns", return_value=0):
            single, repeated, limited = self.session(interact)
        self.assertFalse(single.is_error, single.content)
        self.assertFalse(repeated.is_error, repeated.content)
        self.assertEqual(single.structured_content, repeated.structured_content)
        self.assertEqual(limited.structured_content["error"]["code"], "bound_exceeded")
        self.assertEqual(self.evs.calls, [])

    def test_search_refuses_policy_that_expires_before_the_worker_produces(self):
        now = 0.0
        expiry = 1.0
        run = Slot.run

        async def authority():
            return Authority(
                Principal("https://issuer.example", "subject"),
                frozenset({"search_tools", "get_concept"}),
                "policy",
                expiry,
            )

        async def interact(client):
            nonlocal now
            query = {"query": "get_concept"}
            permitted = await client.call_tool("search_tools", query)
            self.assertFalse(permitted.is_error, permitted.content)
            (row,) = permitted.structured_content["results"]
            self.assertEqual(row["name"], "get_concept")

            loop = asyncio.get_running_loop()
            worker_entered = asyncio.Event()
            allow_produce = Event()

            def hold_worker(slot, produce):
                def after_claim():
                    loop.call_soon_threadsafe(worker_entered.set)
                    if not allow_produce.wait(20):
                        raise AssertionError("Search worker was not released")
                    return produce()

                return run(slot, after_claim)

            with patch.object(Slot, "run", hold_worker):
                async with asyncio.TaskGroup() as tasks:
                    pending = tasks.create_task(client.call_tool("search_tools", query))
                    try:
                        await asyncio.wait_for(worker_entered.wait(), 6)
                        now = expiry
                    finally:
                        allow_produce.set()
            return pending.result()

        with patch("nci_sip_mcp.permissions.time", lambda: now):
            refused = self.session(interact, authority_resolver=authority)
        self.assertTrue(refused.is_error, refused.structured_content)
        self.assertEqual(set(refused.structured_content), {"error"})
        self.assertEqual(refused.structured_content["error"]["code"], "permission_denied")
        self.assertEqual((refused.meta["ttlMs"], refused.meta["cacheScope"]), (0, "private"))
        self.assertEqual(self.evs.calls, [])

    def test_search_ranks_exact_prefix_and_distinct_overlap_then_canonical_name(self):
        fixtures = (
            ("quartz", "Quartz"),
            ("quartz_b", "Quartz"),
            ("quartz_a", "Quartz"),
            ("a_quartz", "Quartz"),
            ("b_jade", "Jade"),
            ("c_both", "Quartz jade"),
            ("z_none", "Unrelated"),
        )
        original = OPERATIONS["get_concept"]
        specs = tuple(replace(original, name=name, title=title) for name, title in fixtures)
        overlapping = ["c_both", "a_quartz", "b_jade", "quartz", "quartz_a"]
        # Quartz matches five rows; adding jade makes b_jade a sixth match.
        cases = (
            ("quartz", ["quartz", "quartz_a", "quartz_b", "a_quartz", "c_both"], False),
            ("quartz jade", overlapping, True),
            ("jade jade quartz", overlapping, True),
            ("unseenword", [], False),
        )

        async def interact(client):
            for query, expected, truncated in cases:
                with self.subTest(query=query):
                    result = await client.call_tool("search_tools", {"query": query})
                    self.assertFalse(result.is_error, result.content)
                    payload = result.structured_content
                    self.assertEqual([row["name"] for row in payload["results"]], expected)
                    self.assertIs(payload["truncated"], truncated)

        with patch("nci_sip_mcp.server.SPECS", specs):
            self.session(interact)

    def test_search_ranks_group_token_overlap(self):
        original = OPERATIONS["get_concept"]
        specs = (
            replace(original, name="a_reference", title="Quartz", group="evs"),
            replace(original, name="b_reference", title="Quartz", group="cadsr"),
        )
        with patch("nci_sip_mcp.server.SPECS", specs):
            result = self.session(
                lambda client: client.call_tool("search_tools", {"query": "quartz cadsr"})
            )
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(
            [row["name"] for row in result.structured_content["results"]],
            ["b_reference", "a_reference"],
        )

    def test_schema_search_trims_without_folding_the_canonical_name(self):
        async def interact(client):
            for query, expected in ((" \tget_concept\n", ["get_concept"]), ("GET_CONCEPT", [])):
                with self.subTest(query=query):
                    result = await client.call_tool(
                        "search_tools", {"query": query, "detail": "schema"}
                    )
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(
                        [row["name"] for row in result.structured_content["results"]], expected
                    )

        self.session(interact)

    def test_search_requires_its_grant_and_filters_dependencies_and_profiles(self):
        cases = (
            ("unified", {"call_tool", "get_concept"}, "get_concept", None),
            ("unified", {"search_tools", "ground_value", "get_concept"}, "ground_value", []),
            (
                "unified",
                {"search_tools", "ground_value", "get_concept", "find_data_elements_for_concept"},
                "ground_value",
                ["ground_value", "find_data_elements_for_concept"],
            ),
            ("evs", {"search_tools", "get_form"}, "get_form", []),
            ("cadsr", {"search_tools", "get_form"}, "get_form", ["get_form"]),
        )

        def verify(profile, grants, query, expected):
            self.settings = replace(self.settings, profile=profile)

            async def authority():
                return Authority(
                    Principal("https://issuer.example", "subject"),
                    frozenset(grants),
                    "policy",
                    time.time() + 60,
                )

            result = self.session(
                lambda client: client.call_tool("search_tools", {"query": query}),
                authority_resolver=authority,
            )
            if expected is None:
                self.assertTrue(result.is_error)
                self.assertEqual(result.structured_content["error"]["code"], "permission_denied")
            else:
                self.assertFalse(result.is_error, result.content)
                self.assertEqual(
                    [row["name"] for row in result.structured_content["results"]], expected
                )

        for case in cases:
            with self.subTest(profile=case[0], grants=case[1], query=case[2]):
                verify(*case)
        self.assertEqual(self.evs.calls, [])

    def test_search_counts_query_and_excerpt_characters_and_complete_schema_bytes(self):
        async def check_text(client):
            for length, rejected in ((127, False), (128, False), (129, True)):
                with self.subTest(query_length=length):
                    result = await client.call_tool("search_tools", {"query": "é".ljust(length)})
                    self.assertEqual(result.is_error, rejected)
            for length, cut in ((159, False), (160, False), (161, True)):
                with (
                    self.subTest(excerpt_length=length),
                    patch.object(OPERATIONS["get_concept"].handler, "__doc__", "x" * length),
                ):
                    result = await client.call_tool("search_tools", {"query": "get_concept"})
                    row = result.structured_content["results"][0]
                    self.assertEqual(row["summary"], "x" * min(length, 160))
                    self.assertEqual("summaryTruncated" in row, cut)
                    if cut:
                        self.assertIs(row["summaryTruncated"], True)

        async def check_schema(client):
            args = {"query": "get_concept", "detail": "schema"}
            original = await client.call_tool("search_tools", args)
            encoded = json.dumps(
                original.structured_content, ensure_ascii=False, separators=(",", ":")
            )
            size = len(encoded.encode("utf-8"))
            self.assertGreater(size, len(encoded))
            for limit, rejected in ((size, False), (size - 1, True)):
                with (
                    self.subTest(schema_byte_limit=limit),
                    patch("nci_sip_mcp.tool_search.MAX_TOOL_SEARCH_SCHEMA_BYTES", limit),
                ):
                    result = await client.call_tool("search_tools", args)
                    self.assertEqual(result.is_error, rejected)
                    if rejected:
                        self.assertEqual(set(result.structured_content), {"error"})
                    else:
                        self.assertEqual(result.structured_content, original.structured_content)

        self.session(check_text)
        target = replace(OPERATIONS["get_concept"], title="Concept details — café")
        with patch("nci_sip_mcp.server.SPECS", (target,)):
            self.session(check_schema)

    def test_search_filters_fresh_target_grants_and_hides_exact_schema_misses(self):
        grants = {"search_tools", "get_concept"}

        async def authority():
            return Authority(
                Principal("https://issuer.example", "subject"),
                frozenset(grants),
                "policy",
                time.time() + 60,
            )

        async def interact(client):
            listing = await client.list_tools()
            self.assertEqual([tool.name for tool in listing.tools], ["search_tools"])
            self.assertEqual((listing.ttl_ms, listing.cache_scope), (0, "private"))
            query = {"query": "get_concept", "detail": "schema"}
            visible = await client.call_tool("search_tools", query)
            grants.remove("get_concept")
            hidden = await client.call_tool("search_tools", query)
            unknown = await client.call_tool("search_tools", query | {"query": "unknown_name"})
            return visible, hidden, unknown

        visible, hidden, unknown = self.session(interact, authority_resolver=authority)
        self.assertFalse(visible.is_error, visible.content)
        self.assertEqual(visible.structured_content["results"][0]["name"], "get_concept")
        self.assertEqual(hidden.structured_content, {"results": [], "truncated": False})
        self.assertEqual(hidden.structured_content, unknown.structured_content)
        self.assertEqual(self.evs.calls, [])

    def test_the_documented_calls_find_describe_and_run_a_tool(self):
        guide = QUICKSTART.split("\n### Compact tool mode\n", 1)[1].split("\n### ", 1)[0]
        self.evs.concepts["C4817"] = concept("C4817", "Ewing Sarcoma", active=True)
        query, call = (json.loads(text) for text in re.findall(r"`(\{[^`]+\})`", guide))
        (detail,) = re.findall(r'`("detail":"[^`]+)`', guide)

        async def follow(client):
            found = await client.call_tool("search_tools", query)
            schema = {"query": call["name"]} | json.loads("{" + detail + "}")
            return (
                found,
                await client.call_tool("search_tools", schema),
                await client.call_tool("call_tool", call),
            )

        found, described, result = self.session(follow)
        self.assertIn(call["name"], [row["name"] for row in found.structured_content["results"]])
        (row,) = described.structured_content["results"]
        self.assertLessEqual(set(call["arguments"]), set(row["inputSchema"]["properties"]))
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(result.structured_content["code"], call["arguments"]["code"])

    def test_compact_input_schema_explains_both_wrapper_fields(self):
        listing = self.session(lambda client: client.list_tools())
        wrapper = next(tool for tool in listing.tools if tool.name == "call_tool")
        fields = wrapper.input_schema["properties"]
        self.assertEqual(
            fields["name"].get("description"), "Exact MCP tool name in the active profile."
        )
        self.assertEqual(
            fields["arguments"].get("description"),
            "The selected tool's typed inputs as a JSON object.",
        )

    def test_compact_omits_prompts_and_refuses_a_granted_typed_prompt(self):
        async def authority():
            grants = {
                "call_tool",
                "resolve_release",
                "find_data_elements_for_concept",
                "get_data_element",
                "get_form",
            }
            return Authority(
                Principal("https://issuer.example", "subject"),
                frozenset(grants),
                "policy",
                time.time() + 60,
            )

        async def interact(client):
            self.assertEqual((await client.list_prompts()).prompts, [])
            with self.assertRaises(MCPError) as refused:
                await client.get_prompt("protocol_authoring", {"concepts": "C3262"})
            self.assertEqual(refused.exception.error.data["error"]["code"], "permission_denied")

        self.session(interact, authority_resolver=authority)

    def test_sdk_rejects_an_invalid_target_success_even_if_the_wrapper_accepts_it(self):
        invalid = {"not_a_concept": True}
        arguments = pinned(code="C3262")
        listing = self.session(lambda client: client.list_tools())
        wrapper = next(tool for tool in listing.tools if tool.name == "call_tool")
        self.assertTrue(Draft202012Validator(wrapper.output_schema).is_valid(invalid))
        with patch("nci_sip_mcp.server.invoke", return_value=invalid):
            compact_result = self.session(
                lambda client: client.call_tool(
                    "call_tool", {"name": "get_concept", "arguments": arguments}
                )
            )
            self.settings = replace(self.settings, mcp_tool_mode="typed")
            typed_result = self.session(lambda client: client.call_tool("get_concept", arguments))
        self.assertTrue(compact_result.is_error)
        self.assertTrue(typed_result.is_error)

    def test_wrapper_rejects_wrong_keys_and_types_before_upstream(self):
        async def authority():
            return Authority(
                Principal("https://issuer.example", "subject"),
                frozenset({"call_tool"}),
                "policy",
                time.time() + 60,
            )

        for payload, parameter, protected in (
            ({"name": "get_concept"}, "arguments", False),
            ({"arguments": {}}, "arguments", False),
            ({"name": "get_concept", "arguments": {}, "extra": True}, "arguments", False),
            ({"name": 42, "arguments": {}}, "name", False),
            ({"name": "get_concept", "arguments": []}, "arguments", False),
            ({"name": "not_an_mcp_tool", "arguments": {}}, "name", False),
            ({"name": 42, "arguments": {}}, "name", True),
        ):
            with self.subTest(payload=payload, protected=protected):
                result = self.session(
                    lambda client, payload=payload: client.call_tool("call_tool", payload),
                    authority_resolver=authority if protected else None,
                )
                self.assertTrue(result.is_error)
                error = result.structured_content["error"]
                self.assertEqual(
                    (error["code"], error["details"]["parameter"]), ("invalid_request", parameter)
                )
        self.assertEqual(self.evs.calls, [])

    def test_dispatch_returns_content_and_audits_the_real_target_once(self):
        with patch("nci_sip_mcp.server.configure_logging"), captured() as logs:
            result = self.session(
                lambda client: client.call_tool(
                    "call_tool", {"name": "get_concept", "arguments": pinned(code="C3262")}
                )
            )
        self.assertFalse(result.is_error, result.content)
        content = result.structured_content
        self.assertEqual(content["code"], "C3262")
        self.assertEqual(content["provenance"]["release"]["identifier"], "26.06e")
        self.assertEqual(json.loads(result.content[0].text), content)
        self.assertEqual([record["tool"] for record in records(logs)], ["get_concept"])

    def test_dispatch_rejects_bad_target_arguments_before_upstream(self):
        result = self.session(
            lambda client: client.call_tool(
                "call_tool", {"name": "get_concept", "arguments": pinned(code=123)}
            )
        )
        self.assertTrue(result.is_error)
        error = result.structured_content or {}
        self.assertEqual(error.get("error", {}).get("code"), "invalid_request")
        self.assertEqual(error["error"]["details"]["parameter"], "arguments.code")
        self.assertEqual(self.evs.calls, [])

    def test_compact_validation_diagnostics_hide_guessed_names_and_name_known_targets(self):
        guessed = "guessedPrivateTool"
        stream = StringIO()
        logging.disable(logging.NOTSET)

        async def interact(client):
            await client.call_tool(guessed, {})
            await client.call_tool(
                "call_tool", {"name": "get_concept", "arguments": pinned(code=123)}
            )

        with redirect_stderr(stream), patch.object(logging.getLogger(), "handlers", []):
            self.session(interact)

        text = stream.getvalue()
        self.assertNotIn(guessed, text)
        self.assertEqual(
            [(entry["tool"], entry["responseCode"]) for entry in records(stream, "call_failed")],
            [(compact(hashed(guessed)), "invalid_request"), ("get_concept", "invalid_request")],
        )

    def test_protected_compact_refusals_do_not_distinguish_restricted_targets(self):
        self.settings = replace(self.settings, profile="evs")
        allowed = {"call_tool", "get_concept"}
        cases = (
            ("native", "get_concept", pinned(code="C3262"), allowed, False),
            ("unknown", "secretMissingTool", {}, allowed, False),
            ("recursive", "call_tool", {}, allowed, False),
            ("cli-only", "release_info", {}, allowed | {"release_info"}, False),
            (
                "profile-excluded",
                "get_data_element",
                {"publicId": "2200604"},
                allowed | {"get_data_element"},
                False,
            ),
            ("denied-target", "get_concept", pinned(code="C3262"), {"call_tool"}, False),
            ("missing-wrapper", "get_concept", pinned(code="C3262"), {"get_concept"}, False),
            ("expired", "get_concept", pinned(code="C3262"), allowed, True),
        )
        message = "Access is not permitted. Contact the service operator to review your access."
        expected = {
            "code": "permission_denied",
            "message": message,
            "correlationId": "compact-refusal",
        }

        def verify(case):
            label, name, args, grants, expired = case
            expiry = time.time() + 60

            async def authority():
                return Authority(
                    Principal("https://issuer.example", "subject"),
                    frozenset(grants),
                    "policy",
                    expiry,
                )

            outer, payload = (
                (name, args)
                if label == "native"
                else ("call_tool", {"name": name, "arguments": args})
            )

            async def interact(client):
                nonlocal expiry
                if expired:
                    expiry = 0
                return await client.call_tool(
                    outer, payload, meta={"correlationId": "compact-refusal"}
                )

            with patch("nci_sip_mcp.server.configure_logging"), captured() as logs:
                result = self.session(interact, authority_resolver=authority)
            self.assertTrue(result.is_error)
            self.assertEqual(result.structured_content, {"error": expected})
            self.assertEqual(result.meta, {"ttlMs": 0, "cacheScope": "private"})
            (completion,) = records(logs)
            self.assertEqual(completion["tool"], compact(hashed(name)))
            self.assertEqual(completion["outboundRequests"], 0)
            self.assertNotIn(name, logs.getvalue())
            self.assertEqual(self.evs.calls, [])

        # A bad profile check must fail the test, not contact caDSR.
        with patch.object(self.context.cadsr, "get_data_element", side_effect=AssertionError):
            for case in cases:
                with self.subTest(case=case[0]):
                    verify(case)

    def test_dispatch_checks_both_grants_again_on_each_request(self):
        grants = {"call_tool", "get_concept"}

        async def authority():
            return Authority(
                Principal("https://issuer.example", "subject"),
                frozenset(grants),
                "policy",
                time.time() + 60,
            )

        async def interact(client):
            arguments = {"name": "get_concept", "arguments": pinned(code="C3262")}
            allowed = await client.call_tool("call_tool", arguments)
            grants.remove("get_concept")
            denied_target = await client.call_tool("call_tool", arguments)
            grants.symmetric_difference_update({"call_tool", "get_concept"})
            denied_wrapper = await client.call_tool("call_tool", arguments)
            return allowed, denied_target, denied_wrapper

        allowed, denied_target, denied_wrapper = self.session(
            interact, authority_resolver=authority
        )
        self.assertFalse(allowed.is_error, allowed.content)
        for result in (denied_target, denied_wrapper):
            self.assertTrue(result.is_error)
            self.assertEqual(result.structured_content["error"]["code"], "permission_denied")
            self.assertEqual(result.meta["cacheScope"], "private")
        self.assertEqual(len(self.evs.calls), 1)


@patch("nci_sip_mcp.server.configure_logging")
class AdmissionTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(isolated_admission())

    def test_another_adapter_cannot_reset_or_replace_process_limits(self, _):
        self.settings = replace(self.settings, tool_starts_per_second=1)
        with patch.object(time, "monotonic_ns", return_value=0):
            self.assertFalse(self.call("get_concept", code="C3262")[0])
            for field, value in (("tool_starts_per_second", 2), ("max_concurrent_calls", 16)):
                with (
                    self.subTest(field),
                    self.assertRaisesRegex(ValueError, f"NCI_SIP_{field.upper()}"),
                ):
                    create_mcp(replace(self.settings, **{field: value}), context=self.context)
            refused, result = self.call("get_concept", code="C3262")
        self.assertTrue(refused)
        self.assertEqual(result["error"]["details"]["bound"], "tool_starts_per_window")

    def test_oversize_queries_do_not_spend_starts_and_stay_invalid_at_capacity(self, _):
        async def interact(client):
            oversized = pinned(query="x" * (MAX_QUERY_TEXT + 1), mode="lexical")
            first = await client.call_tool("search_concepts", oversized)
            self.assertEqual(first.structured_content["error"]["code"], "invalid_request")
            for _ in range(290):
                allowed = await client.call_tool("get_concept", pinned(code="C3262"))
                self.assertFalse(allowed.is_error, allowed.content)
            return await client.call_tool("search_concepts", oversized)

        with patch.object(time, "monotonic_ns", return_value=0):
            refused = self.session(interact)
        error = refused.structured_content["error"]
        self.assertEqual(
            (error["code"], error["details"]["parameter"]), ("invalid_request", "query")
        )
        self.assertEqual(len(self.evs.calls), 290)

    def test_argument_selected_permission_denial_precedes_admission(self, _):
        async def authority():
            return Authority(
                Principal("https://issuer.example", "subject"),
                frozenset({"ground_value", "get_concept", "find_data_elements_for_concept"}),
                "policy",
                time.time() + 60,
            )

        async def interact(client):
            first = await client.call_tool("ground_value", {"text": "neoplasm"})
            self.assertEqual(first.structured_content["error"]["code"], "permission_denied")
            self.assertEqual(self.evs.calls, [])
            for _ in range(290):
                allowed = await client.call_tool("get_concept", pinned(code="C3262"))
                self.assertFalse(allowed.is_error, allowed.content)
            denied = await client.call_tool("ground_value", {"text": "neoplasm"})
            limited = await client.call_tool("ground_value", {"conceptCode": "C3262"})
            return denied.structured_content["error"], limited.structured_content["error"]

        with patch.object(time, "monotonic_ns", return_value=0):
            denied, limited = self.session(interact, authority_resolver=authority)
        self.assertEqual((denied["code"], limited["code"]), ("permission_denied", "bound_exceeded"))
        self.assertEqual(len(self.evs.calls), 290)

    def test_resource_refusals_redact_credentials_in_each_completion_and_sdk_log(self, _):
        marker = "resource-credential-canary"
        self.settings = replace(self.settings, evs_license_key=marker)
        self.context.settings = self.settings

        async def interact(client):
            async with HeldConcepts(self.evs) as held:
                for _ in range(12):
                    held.start(client.call_tool("get_concept", pinned(code="C3262")))
                for _ in range(12):
                    await held.entered()
                for uri in ("cadsr://registry/release", "ncit://concept/26.06e/C3262"):
                    with self.assertRaises(MCPError) as raised:
                        await client.read_resource(uri, meta={"correlationId": marker})
                    error = json.loads(str(raised.exception))["error"]
                    self.assertEqual(
                        (error["code"], error["correlationId"]), ("bound_exceeded", marker)
                    )

        with captured() as completions, sdk_diagnostics() as diagnostics:
            self.session(interact)
        for log in (completions, diagnostics):
            with self.subTest(log="completion" if log is completions else "SDK diagnostic"):
                self.assertNotIn(marker, log.getvalue())
        self.assertEqual(len(records(diagnostics, "diagnostic")), 2)
        self.assertCountEqual(
            [
                (row["tool"], row["correlationId"], row["responseCode"])
                for row in records(completions)
                if row.get("method") == "resources/read"
            ],
            [
                ("registry_resource", "[redacted]", "bound_exceeded"),
                ("concept_resource", "[redacted]", "bound_exceeded"),
            ],
        )

    def test_public_resource_error_ignores_meta_in_wire_and_both_logs(self, _):
        marker = "ordinary-resource-credential"
        self.settings = replace(self.settings, evs_license_key=marker)
        self.context.settings = self.settings

        async def interact(client):
            with self.assertRaises(MCPError) as raised:
                await client.read_resource(
                    "ncit://concept/26.06e/C987654321", meta={"correlationId": marker}
                )
            return json.loads(str(raised.exception))["error"]

        with captured() as completions, sdk_diagnostics() as diagnostics:
            error = self.session(interact)

        self.assertEqual(error["code"], "not_found")
        self.assertNotIn(marker, diagnostics.getvalue())
        self.assertEqual(len(records(diagnostics, "diagnostic")), 1)
        (row,) = records(completions)
        self.assertNotEqual(error["correlationId"], marker)
        self.assertEqual(
            (row["correlationId"], row["responseCode"]), (error["correlationId"], "not_found")
        )

    def test_worker_submission_failure_returns_the_reserved_slot(self, _):
        args = pinned(code="C3262")

        async def interact(client):
            with patch.object(anyio.to_thread, "run_sync", side_effect=RuntimeError("not started")):
                failed = await client.call_tool("get_concept", args)
            self.assertTrue(failed.is_error, failed.content)
            async with HeldConcepts(self.evs) as held:
                first, slot = await held.start_held(client.call_tool("get_concept", args))
                for _ in range(11):
                    await held.start_held(client.call_tool("get_concept", args))
                full = await client.call_tool("get_concept", args)
                self._assert_full(full)
                self.assertEqual(self.evs.calls, [])
                held.gates[slot].set()
                self.assertFalse((await first).is_error)
                held.gates.append(Event())
                await held.start_held(client.call_tool("get_concept", args))
                self._assert_full(await client.call_tool("get_concept", args))
                self.assertEqual(len(self.evs.calls), 1)

        with patch.object(time, "monotonic_ns", return_value=0):
            self.session(interact)
        self.assertEqual(len(self.evs.calls), 13)

    def _assert_full(self, result):
        self.assertTrue(result.is_error, result.content)
        error = result.structured_content["error"]
        self.assertEqual(error["code"], "bound_exceeded")
        self.assertEqual(
            error["details"], {"bound": "concurrent_mcp_calls", "limit": 12, "reached": 12}
        )

    def test_sliding_start_limit_refuses_before_work_and_expires_at_one_second(self, _):
        async def interact(client):
            args = pinned(code="C3262")
            clock = [0]
            with patch.object(time, "monotonic_ns", side_effect=lambda: clock[0]):
                first = await client.call_tool("get_concept", args)
                self.assertFalse(first.is_error, first.content)
                clock[0] = 500_000_000
                for _ in range(289):
                    result = await client.call_tool("get_concept", args)
                    self.assertFalse(result.is_error, result.content)
                invalid = await client.call_tool("get_concept", {})
                clock[0] = 999_999_999
                refused = await client.call_tool(
                    "get_concept", args, meta={"correlationId": "rate"}
                )
                clock[0] = 1_000_000_000
                resumed = await client.call_tool("get_concept", args)
                full_again = await client.call_tool(
                    "get_concept", args, meta={"correlationId": "rate-again"}
                )
            return invalid, refused, resumed, full_again

        with captured() as stream:
            invalid, refused, resumed, full_again = self.session(interact)

        self.assertEqual(invalid.structured_content["error"]["code"], "invalid_request")
        self.assertFalse(resumed.is_error, resumed.content)
        details = {
            "bound": "tool_starts_per_window",
            "limit": 290,
            "reached": 290,
            "windowMs": 1000,
        }
        self._assert_rate_refusal(refused, "rate", details)
        self._assert_rate_refusal(full_again, "rate-again", details)
        self.assertEqual(len(self.evs.calls), 291)
        self._assert_refusals(
            stream,
            details,
            [("rate", "tools/call", "get_concept"), ("rate-again", "tools/call", "get_concept")],
        )

    def _assert_rate_refusal(self, result, correlation, details):
        self.assertTrue(result.is_error, result.content)
        error = result.structured_content["error"]
        self.assertEqual((error["code"], error["correlationId"]), ("bound_exceeded", correlation))
        self.assertEqual(error["details"], details)
        self.assertEqual((result.meta["ttlMs"], result.meta["cacheScope"]), (0, "private"))

    def _assert_refusals(self, stream, details, requests):
        ids = {correlation for correlation, _, _ in requests}
        expected = [
            {
                "correlationId": correlation,
                "method": method,
                "tool": tool,
                "responseCode": "bound_exceeded",
                "outboundRequests": 0,
            }
            | details
            for correlation, method, tool in requests
        ]
        keys = expected[0]
        self.assertCountEqual(
            [
                {key: row.get(key) for key in keys}
                for row in records(stream)
                if row["correlationId"] in ids
            ],
            expected,
        )

    def test_mixed_workers_use_shared_slots_until_exit_even_if_client_cancels(self, _):
        uri = "ncit://concept/26.06e/C3262"
        args = pinned(code="C3262")

        async def interact(client):
            async with HeldConcepts(self.evs) as held:
                cancelled, _ = await held.start_held(client.call_tool("get_concept", args))
                read, read_slot = await held.start_held(client.read_resource(uri))
                for _ in range(5):
                    held.start(client.call_tool("get_concept", args))
                    held.start(client.read_resource(uri))
                for _ in range(10):
                    await held.entered()
                cancelled.cancel()
                await asyncio.gather(cancelled, return_exceptions=True)
                refused = await client.call_tool(
                    "get_concept", args, meta={"correlationId": "concurrent-tool"}
                )
                self._assert_full(refused)
                with self.assertRaises(MCPError) as rejected:
                    await client.read_resource(uri, meta={"correlationId": "concurrent-read"})
                self.assertEqual(self.evs.calls, [])
                held.gates[read_slot].set()
                await read
                resumed = await client.call_tool("get_concept", args)
                self.assertFalse(resumed.is_error, resumed.content)
                # The six held tools and the resumed tool spent seven starts.
                await self._fill_remaining_window(client)
                return refused, json.loads(str(rejected.exception))

        with captured() as stream, patch.object(time, "monotonic_ns", return_value=0):
            refused, read_error = self.session(interact)

        self.assertTrue(refused.is_error, refused.content)
        for error, correlation in (
            (refused.structured_content["error"], "concurrent-tool"),
            (read_error["error"], "concurrent-read"),
        ):
            self.assertEqual(
                (error["code"], error["correlationId"]), ("bound_exceeded", correlation)
            )
            self.assertEqual(
                error["details"], {"bound": "concurrent_mcp_calls", "limit": 12, "reached": 12}
            )
        self._assert_refusals(
            stream,
            {"bound": "concurrent_mcp_calls", "limit": 12, "reached": 12, "windowMs": None},
            [
                ("concurrent-tool", "tools/call", "get_concept"),
                ("concurrent-read", "resources/read", "concept_resource"),
            ],
        )

    async def _fill_remaining_window(self, client):
        for _ in range(283):
            allowed = await client.call_tool("get_concept", pinned(code="C3262"))
            self.assertFalse(allowed.is_error, allowed.content)
        refused = await client.call_tool("get_concept", pinned(code="C3262"))
        self.assertEqual(
            refused.structured_content["error"]["details"]["bound"], "tool_starts_per_window"
        )


class UpstreamFramingTest(ServerFixture, ServerTestCase):
    def test_unrepresentable_upstream_length_returns_a_structured_mcp_error(self):
        self.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
        sys.set_int_max_str_digits(1000)
        row = terminology_row()
        body = json.dumps([row]).encode()
        malformed = b"HTTP/1.1 200 OK\r\nContent-Length: " + b"9" * 5000 + b"\r\n\r\n" + body
        server = self.serve(Reply(body=body), Reply(raw_response=malformed))
        self.context.evs = EVSClient(server.url, max_attempts=1, user_agent=product_user_agent())

        async def interact(client):
            valid = await client.call_tool("list_terminologies", {})
            invalid = await client.call_tool("list_terminologies", {})
            return valid, invalid

        valid, invalid = self.session(interact)
        self.assertFalse(valid.is_error)
        self.assertEqual(valid.structured_content["terminologies"][0]["release"], row["version"])
        self.assertEqual(len(server.seen), 2)
        error = (invalid.structured_content or {}).get("error", {})
        self.assertEqual((invalid.is_error, error.get("code")), (True, "upstream_unavailable"))


class RedirectErrorTest(ServerFixture, ServerTestCase):
    def upstream(self, origin, *, credential="fixture-user:fixture-password"):
        self.settings = replace(
            self.settings,
            cadsr_base_url=origin,
            cadsr_ftp_url=origin,
            evs_base_url=origin,
            evs_fhir_base_url=origin,
            ssis_sparql_url=origin,
            cadsr_credential=credential,
        )
        self.context = Context(self.settings, embedding_provider=self.context.embedding_provider)

    def assert_redirect_error(self, result, surface, status, **detail):
        failed, envelope = result
        self.assertTrue(failed)
        self.assertEqual(envelope["error"]["code"], "upstream_unavailable")
        self.assertEqual(
            envelope["error"]["details"],
            {"surface": surface, "status": status, "attempts": 1, **detail},
        )

    @patch.dict(os.environ, {"no_proxy": "127.0.0.1,private-redirect-host.invalid"})
    def test_cadsr_match_redirect_keeps_target_text_out_of_mcp_and_logs(self):
        server = self.serve()
        target_host = "private-redirect-host.invalid"
        target_port = 65535
        if target_port == server.server_port:
            target_port -= 1
        location = (
            f"http://{target_host}:{target_port}/private-path?private-query=yes#private-fragment"
        )
        server.script.append(Reply(307, headers={"Location": location}))
        self.upstream(server.url)

        with captured() as stream:
            result = self.call("match_data_elements", entities=[{"name": "Height"}])

        (completion,) = records(stream)
        self.assertEqual(completion["responseCode"], "upstream_unavailable")
        transcript = json.dumps(result) + stream.getvalue()
        for secret in (target_host, "private-path", "private-query", "private-fragment"):
            self.assertNotIn(secret, transcript)
        # A port is a decimal token, not coincidental digits in hashes or timestamps.
        self.assertNotRegex(transcript, rf"(?<![\w.]){target_port}(?![\w.])")
        self.assert_redirect_error(result, "cadsr", 307, redirectTarget="different_origin")

    def redirect_to(self, origin, location):
        self.upstream(origin, credential=None)
        headers = Message()
        headers["Location"] = location

        # Standard ports and non-loopback hosts are symbolic here. The real opener runs
        # in the loopback tests; this response enters HttpClient with the actual request URL.
        def redirected(request, _timeout):
            raise HTTPError(request.full_url, 302, "redirect refused", headers, BytesIO())

        with patch("nci_sip_mcp.http_client._open", side_effect=redirected):
            return self.call("resolve_registry_release")

    def test_cadsr_redirect_compares_only_the_resolved_origins(self):
        secure = "https://registry.invalid"
        cases = (
            (secure, "../other?a=b#anchor", "same_origin"),
            (secure, "https://registry.invalid:443/other", "same_origin"),
            ("http://registry.invalid:80", "http://registry.invalid/other", "same_origin"),
            (secure, "http://registry.invalid:443/other", "different_origin"),
            (secure, "https://registry.invalid:444/other", "different_origin"),
            (secure, "//other.invalid/other", "different_origin"),
            (secure, "https://REGISTRY.INVALID/other", "same_origin"),
            ("https://[2001:db8::1]", "https://[2001:0DB8:0:0:0:0:0:1]:443/a", "same_origin"),
            ("https://[2001:db8::1]", "https://[3001:db8::1]/a", "different_origin"),
        )
        for origin, target, expected in cases:
            with self.subTest(origin=origin, target=target):
                result = self.redirect_to(origin, target)
                self.assert_redirect_error(result, "cadsr", 302, redirectTarget=expected)

    def test_cadsr_redirect_withholds_unusable_location_in_mcp_errors(self):
        origin = "https://registry.invalid"
        for target in (
            "",
            "https:/registry.invalid/path",
            "https://registry.invalid:65536/path",
            "https://[::1]suffix/path",
            "https://registry.invalid/malformed%2",
            "https://registry.invalid/white space",
            "ftp://registry.invalid/path",
            "https://user@registry.invalid/path",
        ):
            with self.subTest(target=target):
                result = self.redirect_to(origin, target)
                self.assert_redirect_error(result, "cadsr", 302, withheld=["redirectTarget"])

        result = self.redirect_to(
            "https://xn--bcher-kva.invalid", "https://b%C3%BCcher.invalid/other"
        )
        self.assert_redirect_error(result, "cadsr", 302, withheld=["redirectTarget"])

    @patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
    def test_cadsr_redirect_uses_the_ascii_wire_value_without_field_edge_ows(self):
        withheld = {"withheld": ["redirectTarget"]}
        for location, details in (
            (b"/next \t", {"redirectTarget": "same_origin"}),
            (b"/ne\txt \t", withheld),
            (b"https://b\xc3\xbccher.invalid/next", withheld),
            (b"https://b\xfccher.invalid/next", withheld),
            (b"https://fa%C3%9F.invalid/next", withheld),
            (b"https://cadsrapi%E2%80%8C.invalid/next", withheld),
            (b"https://cadsrapi%E2%80%8D.invalid/next", withheld),
            (b"https://%EF%BD%83adsrapi.invalid/next", withheld),
        ):
            with self.subTest(location=location):
                response = (
                    b"HTTP/1.1 302 Found\r\nLocation: "
                    + location
                    + b"\r\nContent-Length: 0\r\n\r\n"
                )
                self.upstream(self.serve(Reply(raw_response=response)).url)
                self.assert_redirect_error(
                    self.call("resolve_registry_release"), "cadsr", 302, **details
                )

    @patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
    def test_duplicate_location_fields_are_withheld_without_selecting_one(self):
        response = Reply(302, headers={"Location": "/first-private", "location": "/second-private"})
        server = self.serve(response)
        self.upstream(server.url)

        with captured() as stream:
            result = self.call("list_contexts")

        (completion,) = records(stream)
        self.assertEqual(completion.get("withheld"), ["redirectTarget"])
        transcript = json.dumps(result) + stream.getvalue()
        self.assertNotIn("first-private", transcript)
        self.assertNotIn("second-private", transcript)
        self.assert_redirect_error(result, "cadsr", 302, withheld=["redirectTarget"])

    @patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
    def test_evs_and_ssis_redirects_keep_status_only_details(self):
        response = Reply(302, headers={"Location": "/do-not-follow"})
        for surface, tool, arguments in (
            ("evs", "resolve_release", {"terminology": "ncit"}),
            ("ssis_sparql", "find_data_elements_for_concept", {"conceptCode": "C3262"}),
        ):
            with self.subTest(surface=surface):
                self.upstream(self.serve(response).url)
                result = self.call(tool, **arguments)
                self.assert_redirect_error(result, surface, 302)


class RetrievalProvenanceTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.tick = 0
        clock = self.enterContext(patch("nci_sip_mcp.models.datetime"))
        clock.now.side_effect = lambda _: datetime.fromisoformat(self.now())

    @staticmethod
    def time(tick):
        return f"2026-10-01T00:00:{tick:02}Z"

    def now(self):
        return self.time(self.tick)

    def received(self, value):
        self.tick += 1
        return value

    def _clock_concept_lookup(self):
        ssis = FakeSSIS(self.settings)
        self.context.ssis = ssis
        self.enterContext(
            patch.object(
                ssis,
                "find_data_elements",
                side_effect=lambda *a, **k: self.received([element("1")]),
            )
        )
        self.enterContext(
            patch.object(
                ssis,
                "find_permissible_values",
                side_effect=lambda *a, **k: self.received(
                    [{"id": "1", "value": "literal", "concept": NCIT + "C3262"}]
                ),
            )
        )

    def test_concept_lookup_dates_each_group_after_its_own_response(self):
        self._clock_concept_lookup()

        error, result = self.call(
            "find_data_elements_for_concept", conceptCode="C3262", includePermissibleValues=True
        )

        self.assertFalse(error, result)
        self.assertEqual(
            [
                result[group][0]["provenance"]["retrievedAt"]
                for group in ("dataElements", "permissibleValues")
            ],
            [self.time(1), self.time(2)],
        )

    def test_concept_lookup_cursor_survives_new_read_times_for_the_same_rows(self):
        self._clock_concept_lookup()
        arguments = {"conceptCode": "C3262", "includePermissibleValues": True, "limit": 1}
        error, first = self.call("find_data_elements_for_concept", **arguments)
        self.assertFalse(error, first)

        error, second = self.call(
            "find_data_elements_for_concept", **arguments, cursor=first["nextCursor"]
        )

        self.assertFalse(error, second)
        self.assertEqual(second["dataElements"], [])
        self.assertEqual(
            [
                (row["value"], row["provenance"]["retrievedAt"])
                for row in second["permissibleValues"]
            ],
            [("literal", self.time(4))],
        )
        self.assertNotIn("nextCursor", second)

    def test_graph_grounding_dates_each_hop_after_its_own_response(self):
        ssis = FakeSSIS(self.settings)
        self.context.ssis = ssis
        with (
            patch.object(
                ssis,
                "find_data_elements",
                side_effect=lambda *a, **k: self.received([element("1")]),
            ),
            patch.object(
                ssis,
                "find_permissible_values",
                side_effect=lambda *a, **k: self.received(
                    [{"id": "1", "value": "literal", "concept": NCIT + "C3262"}]
                ),
            ),
        ):
            error, result = self.call("ground_value", conceptCode="C3262", release="26.06e")

        self.assertFalse(error, result)
        self.assertEqual(result["dataElements"][0]["provenance"]["retrievedAt"], self.time(1))
        self.assertEqual(result["permissibleValues"][0]["provenance"]["retrievedAt"], self.time(2))
        self.assertEqual(result["provenance"]["retrievedAt"], self.time(2))

    def test_gdc_stored_value_is_dated_after_the_maps_response(self):
        with (
            patch.object(
                self.evs,
                "get_gdc_mapset",
                create=True,
                side_effect=lambda *a: self.received(
                    {"code": "NCIt_Maps_To_GDC", "version": "26.06e"}
                ),
            ),
            patch.object(
                self.evs,
                "get_gdc_maps",
                create=True,
                side_effect=lambda *a: self.received([gdc_map("C3262")]),
            ),
        ):
            error, result = self.call(
                "resolve_stored_value", conceptCode="C3262", commons="GDC", release="26.06e"
            )

        self.assertFalse(error, result)
        self.assertEqual(result["storedValues"][0]["provenance"]["retrievedAt"], self.time(2))

    def test_harmonization_keeps_the_times_of_later_and_reused_matches(self):
        def entity_response(entity, _headers):
            return self.received({"entity": entity["entity"], "matches": [cde_row()]})

        def value_response(entities, _headers):
            return self.received(
                [{"name": item["name"], "matches": [vm_row()]} for item in entities]
            )

        with (
            patch.object(self.context.cadsr, "match_data_element", side_effect=entity_response),
            patch.object(self.context.cadsr, "match_value_meanings", side_effect=value_response),
        ):
            error, result = self.call(
                "harmonize_data_dictionary",
                columns=[
                    {"name": "First", "sampleValues": ["Male"]},
                    {"name": "Second", "sampleValues": ["Female"]},
                    {"name": "First", "sampleValues": ["Male"]},
                ],
            )

        self.assertFalse(error, result)
        self.assertEqual(
            [
                (
                    col["matches"][0]["dataElement"]["provenance"]["retrievedAt"],
                    col["permissibleValueAlignment"][0]["item"]["provenance"]["retrievedAt"],
                )
                for col in result["columns"]
            ],
            [
                (self.time(1), self.time(3)),
                (self.time(2), self.time(4)),
                (self.time(1), self.time(3)),
            ],
        )
        self.assertEqual(result["provenance"]["retrievedAt"], self.time(1))

    def test_cohort_dates_child_batches_and_exclusions_at_their_responses(self):
        self.evs.concepts = {
            row["code"]: row
            for row in (
                concept(
                    "C1",
                    active=True,
                    children=[{"code": "C2"}, {"code": "C3"}],
                    roles=[{"code": "R135", "type": "Excludes", "relatedCode": "C2"}],
                ),
                concept("C2", active=True, children=[{"code": "C4"}]),
                concept("C3", active=True),
                concept("C4", active=True),
            )
        }
        original = self.evs.get_concepts_by_codes
        stamps = {}

        def batch_response(codes, release, include):
            if list(codes) == ["C2", "C3"]:
                raise UpstreamTooLargeError("Split this fixture response")
            rows = self.received(original(codes, release, include))
            stamps[tuple(codes), include] = self.now()
            return rows

        with patch.object(self.evs, "get_concepts_by_codes", side_effect=batch_response):
            error, result = self.call(
                "expand_cohort", conceptCode="C1", maxDepth=2, includeNegative=True
            )

        self.assertFalse(error, result)
        root = stamps[("C1",), "minimal,children"]
        lower = stamps[("C2",), "minimal,children"]
        excluded = stamps[("C1",), "minimal,roles"]
        base = "https://evs.test/api/v1/concept/ncit_26.06e"
        root_read = (f"{base}?list=C1&include=minimal%2Cchildren", root)
        lower_read = (f"{base}?list=C2&include=minimal%2Cchildren", lower)
        role_read = (f"{base}?list=C1&include=minimal%2Croles", excluded)

        def producing_read(provenance):
            return provenance["sourceUri"], provenance["retrievedAt"]

        self.assertNotEqual(root, lower)
        self.assertEqual(producing_read(result["provenance"]), root_read)
        self.assertEqual(
            {
                (edge["sourceCode"], edge["targetCode"]): producing_read(edge["provenance"])
                for edge in result["edges"]
                if edge["provenance"]["relationship"]["kind"] == "child"
            },
            {("C2", "C1"): root_read, ("C3", "C1"): root_read, ("C4", "C2"): lower_read},
        )
        self.assertEqual(
            [producing_read(row["provenance"]) for row in result["excluded"]],
            [role_read],
        )


@patch("nci_sip_mcp.server.configure_logging")
class ServerTest(ServerFixture):
    def test_retired_data_element_search_returns_unknown_tool(self, _):
        result = self.session(
            lambda client: client.call_tool(
                "search_data_elements", {"query": "stage", "mode": "semantic"}
            )
        )

        self.assertEqual(
            [item.text for item in result.content], ["Unknown tool: search_data_elements"]
        )
        self.assertTrue(result.is_error)
        self.assertIsNone(result.structured_content)

    def test_hidden_tool_with_invalid_arguments_keeps_the_unknown_tool_result(self, _):
        self.settings = replace(self.settings, profile="cadsr")
        result = self.session(lambda client: client.call_tool("get_concept", {}))
        self.assertTrue(result.is_error)
        self.assertIsNone(result.structured_content)
        self.assertEqual([item.text for item in result.content], ["Unknown tool: get_concept"])
        self.assertEqual(self.evs.calls, [])

    def test_a_tool_name_does_not_resolve_as_a_prompt(self, _):
        async def unknown_prompt(mode):
            server = create_mcp(self.settings, context=self.context)
            async with Client(server, mode=mode) as client:
                with self.assertRaises(MCPError) as raised:
                    await client.get_prompt("get_concept")
                self.assertEqual(
                    raised.exception.error.model_dump(exclude_none=True),
                    {"code": -32602, "message": "Unknown prompt: get_concept"},
                )

        for mode in ("auto", "legacy"):
            with self.subTest(mode=mode):
                asyncio.run(unknown_prompt(mode))

    def test_a_missing_prompt_argument_is_an_invalid_request(self, _):
        async def incomplete(mode):
            server = create_mcp(self.settings, context=self.context)
            async with Client(server, mode=mode) as client:
                with self.assertRaises(MCPError) as raised:
                    await client.get_prompt("protocol_authoring")
                self.assertEqual(
                    raised.exception.error.model_dump(exclude_none=True),
                    {"code": -32602, "message": "Missing required prompt arguments: concepts"},
                )

        for mode in ("auto", "legacy"):
            with self.subTest(mode=mode):
                asyncio.run(incomplete(mode))

    def test_an_unknown_prompt_argument_is_refused_by_name(self, _):
        async def refusal(mode, arguments):
            server = create_mcp(self.settings, context=self.context)
            async with Client(server, mode=mode) as client:
                with self.assertRaises(MCPError) as raised:
                    await client.get_prompt("protocol_authoring", arguments)
                return raised.exception.error.model_dump(exclude_none=True)

        cases = (
            ({"concepts": "C3262", "relase": "26.06e"}, "Unknown prompt arguments: relase"),
            (
                {"concept": "C3262"},
                "Missing required prompt arguments: concepts. Unknown prompt arguments: concept",
            ),
        )
        for mode in ("auto", "legacy"):
            for arguments, message in cases:
                with self.subTest(mode=mode, arguments=arguments):
                    self.assertEqual(
                        asyncio.run(refusal(mode, arguments)), {"code": -32602, "message": message}
                    )

    def test_a_surface_without_prompts_answers_every_prompt_request_as_unknown(self, _):
        async def refusal(name, arguments):
            server = create_mcp(self.settings, context=self.context)
            async with Client(server) as client:
                with self.assertRaises(MCPError) as raised:
                    await client.get_prompt(name, arguments)
                return raised.exception.error.model_dump(exclude_none=True)

        unified = self.settings
        requests = (
            ("no_such_prompt", None),
            ("protocol_authoring", None),
            ("protocol_authoring", {"concepts": "C3262"}),
        )
        for surface in ({"mcp_tool_mode": "compact"}, {"profile": "evs"}):
            self.settings = replace(unified, **surface)
            for name, arguments in requests:
                with self.subTest(surface=surface, name=name, arguments=arguments):
                    self.assertEqual(
                        asyncio.run(refusal(name, arguments)),
                        {"code": -32602, "message": f"Unknown prompt: {name}"},
                    )

    def test_server_reports_its_version_and_its_instructions(self, _):
        async def server_info(client):
            return client.server_info, client.instructions

        info, instructions = self.session(server_info)

        self.assertEqual(
            (info.name, info.version), ("nci-sip-mcp", metadata.version("nci-sip-mcp"))
        )
        self.assertRegex(instructions, r"2026-07-28 HTTP.*per call")
        self.assertRegex(instructions, r"pin.*handshake.*stdio")
        self.assertRegex(instructions, r"pass.*release.*first result's provenance.*stable")
        self.assertEqual(instructions, INSTRUCTIONS)

    def test_release_parameter_descriptions_explain_sessionless_resolution(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        for name in ("get_concept", "expand_cohort"):
            with self.subTest(tool=name):
                description = tools[name].input_schema["properties"]["release"]["description"]
                self.assertRegex(description, r"Sessionless.*HTTP.*per call")

    def test_tools_are_registered_with_descriptions_and_closed_value_sets(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        self.assertEqual(len(tools), 30)
        # The closed value sets are advertised in the schemas, wherever the
        # schema generator puts them.
        traverse_schema = json.dumps(tools["get_concept_neighborhood"].input_schema)
        for value in ("parent", "inverseRole", "inverseAssociation"):
            self.assertIn(f'"{value}"', traverse_schema)
        self.assertIn('"hybrid"', json.dumps(tools["search_concepts"].input_schema))
        for term in ("release", "include", "semanticType"):
            self.assertIn(term, tools["get_concept"].description)
        for term in ("depth", "exact=false", "budgetPerKind"):
            self.assertIn(term, tools["get_concept_neighborhood"].description)

    def test_search_description_advertises_pagination_without_nonexistent_truncation(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        description = tools["search_concepts"].description
        self.assertIn("totalKnown", description)
        self.assertIn("nextCursor", description)
        search_contract = description.split("Call elapsed-time budget:", 1)[0]
        self.assertNotIn("truncation", search_contract)

    def test_deadline_bound_tools_publish_the_whole_call_budget_contract(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        self.assertIn(
            "\n\nCall elapsed-time budget: 50 s by default, shared across upstream work. "
            "A stalled body read may overrun by its open-time socket timeout, capped by "
            "NCI_SIP_TIMEOUT_SECONDS (NCI_SIP_MATCH_TIMEOUT_SECONDS for matching); DNS/connection "
            "setup is not a hard real-time cutoff. Except on API wait refusals or overload, "
            "parent/child hierarchy and neighborhood walks preserve verified partial results "
            "without nextCursor: the first bound remains, else "
            "truncation.bound is deadline with limit/reached in ms; before a verified start, "
            "upstream_unavailable. Ask for less depth/fewer kinds or retry.\n",
            tools["search_concepts"].description,
        )

    def test_protected_cadsr_tools_state_the_credential_requirement_and_no_other_tool_does(self, _):
        requirement = (
            "a caDSR credential accepted by the configured endpoint; the staging endpoint also "
            "needs the NIH VPN."
        )
        expected = {
            "match_data_elements": "Requires " + requirement,
            "list_contexts": "Requires " + requirement,
            "harmonize_data_dictionary": "Its CDE matching calls require " + requirement,
        }
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        for name, sentence in expected.items():
            with self.subTest(name):
                self.assertIn(sentence, " ".join(tools[name].description.split()))
                self.assertIn(sentence, " ".join(TOOLS[name]["summary"].split()))
                self.assertNotIn("401", tools[name].description)
                self.assertNotIn("401", TOOLS[name]["summary"])
        for name, tool in tools.items():
            if name not in expected:
                with self.subTest(other=name):
                    self.assertNotIn("NIH VPN", tool.description)
                    self.assertNotIn("staging", tool.description)

    def test_cde_matching_descriptions_expose_the_deprecation_gap(self, _):
        expected = (
            "caDSR has deprecated the CDE Match operation used for data-element matching; "
            "no replacement is available. These calls continue while caDSR serves the "
            "operation. Withdrawal is reported as upstream_unavailable."
        )
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        for name in ("match_data_elements", "harmonize_data_dictionary"):
            for surface, description in (
                ("MCP", tools[name].description),
                ("specification", TOOLS[name]["summary"]),
            ):
                with self.subTest(tool=name, surface=surface):
                    self.assertEqual(" ".join(description.split("\n\n")[0].split()), expected)

    def test_only_matching_and_grounding_descriptions_guide_curator_review(self, _):
        sentence = "Use these results as candidates for curator review, not as approved mappings."
        positions = {
            "match_data_elements": 1,
            "match_value_meanings": 0,
            "harmonize_data_dictionary": 1,
            "ground_value": 0,
        }
        tools = self.session(lambda client: client.list_tools()).tools
        for surface, descriptions in (
            ("MCP", {tool.name: tool.description for tool in tools}),
            ("specification", {name: tool["summary"] for name, tool in TOOLS.items()}),
        ):
            with self.subTest(surface=surface):
                self.assertEqual(
                    {
                        name
                        for name, text in descriptions.items()
                        if sentence in " ".join(text.split())
                    },
                    set(positions),
                )
            for name, position in positions.items():
                with self.subTest(tool=name, surface=surface):
                    paragraph = descriptions[name].split("\n\n")[position]
                    self.assertEqual(" ".join(paragraph.split()), sentence)

    def test_tool_titles_follow_the_specification_in_each_profile(self, _):
        for profile in ("evs", "cadsr", "unified"):
            self.settings = replace(self.settings, profile=profile)
            tools = self.session(lambda client: client.list_tools()).tools
            for tool in tools:
                with self.subTest(profile=profile, tool=tool.name):
                    self.assertIsInstance(tool.title, str)
                    self.assertTrue(tool.title.strip())
                    self.assertEqual(tool.title, TOOLS[tool.name]["title"])

    def test_schemas_carry_no_generated_titles_and_output_schemas_name_their_root(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        def text_titles(schema):
            # A property named "title" holds a schema, not text; only text titles count.
            if isinstance(schema, list):
                return [found for item in schema for found in text_titles(item)]
            if not isinstance(schema, dict):
                return []
            own = [schema["title"]] if isinstance(schema.get("title"), str) else []
            return own + text_titles(list(schema.values()))

        for name, tool in tools.items():
            titles = text_titles(tool.output_schema)
            self.assertEqual(titles, [f"{name} result"], name)
            self.assertNotIn("RootModel", json.dumps(tool.output_schema))
            self.assertEqual(text_titles(tool.input_schema), [], name)

    def test_every_parameter_of_every_tool_is_described_and_extras_are_closed(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        def undescribed(schema):
            records = [schema, *schema.get("$defs", {}).values()]
            return [
                name
                for record in records
                for name, spec in record.get("properties", {}).items()
                if not spec.get("description", "").strip()
            ]

        for name, tool in tools.items():
            self.assertEqual(undescribed(tool.input_schema), [], name)
            self.assertIs(tool.input_schema["additionalProperties"], False, name)
            for record, definition in tool.input_schema.get("$defs", {}).items():
                self.assertIs(definition.get("additionalProperties"), False, (name, record))

    def test_input_schemas_state_what_the_specification_says_of_each_argument(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        for name, spec in TOOLS.items():
            schema = tools[name].input_schema
            specified = _specified(spec)
            served = {key: _served_as(schema, key, specified[key]) for key in specified}
            self.assertEqual(served, specified, name)

    def test_first_sentences_are_one_plain_sentence_free_of_cache_vocabulary(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        banned = re.compile(r"TTL|cache|budget|replay|0/private", re.IGNORECASE)

        for name, tool in tools.items():
            first = re.match(r"(.*?\.)(\s|$)", tool.description, flags=re.DOTALL)
            self.assertIsNotNone(first, name)
            self.assertNotIn("\n\n", first.group(1), name)
            self.assertIsNone(banned.search(first.group(1)), (name, first.group(1)))

    def test_descriptions_name_only_documented_workflow_and_error_steps(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        def texts(tool):
            """The tool's description and the description of each parameter and record field."""

            schema = tool.input_schema
            records = [schema, *schema.get("$defs", {}).values()]
            fields = [f for r in records for f in r.get("properties", {}).values()]
            return [tool.description, *(f.get("description", "") for f in fields)]

        for name, tool in tools.items():
            named = {
                other
                for other in tools
                if other != name and any(re.search(rf"\b{other}\b", t) for t in texts(tool))
            }
            expected = _tool_guidance_references(name)
            self.assertEqual(named, expected, name)

    def test_the_instructions_carry_the_tool_selection_map_and_the_release_rule_once(self, _):
        # Each decision: the tools one line of the map sets side by side, and the wording that
        # says when to pick which.
        decisions = [
            (("get_concept", "get_concepts", "search_concepts"), "several codes"),
            (
                ("get_concept_hierarchy", "get_concept_neighborhood", "expand_cohort"),
                "parents, children or paths to the root.*roles and associations too.*exclusion",
            ),
            (("get_concept_subsets", "expand_value_set"), "members of a subset"),
            (
                ("get_data_element", "match_data_elements"),
                "question text.*candidates from a described column or field",
            ),
            (
                ("find_data_elements_for_concept", "get_data_element", "conceptAssociations"),
                "Data element to concepts",
            ),
            (("resolve_stored_value", "get_code_map"), "crdcName"),
            (("resolve_retired_code", "get_concept_mappings", "get_form"), "retired"),
            (("list_classification_schemes", "get_data_element", "OP-C13"), "not served"),
            (("get_release_alignment",), "before joining"),
        ]
        lines = INSTRUCTIONS.splitlines()

        for names, wording in decisions:
            named = [ln for ln in lines if _names_all(ln, names)]
            self.assertTrue(any(re.search(wording, ln) for ln in named), (names, wording))
        self.assertEqual(INSTRUCTIONS.count("first implicit pin"), 1)
        tools = self.session(lambda client: client.list_tools()).tools
        self.assertEqual([t.name for t in tools if "implicit pin" in t.description], [])

    def test_every_upstream_gap_requirement_id_stays_in_the_description_that_stated_it(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        # Requirement signals to the EVS and caDSR teams, taken from the descriptions of the
        # milestone before the rewrite; removing one would silence the signal.
        stated = {
            "get_concept_for_permissible_value": {"OP-C10"},
            "get_permissible_value": {"OP-C10"},
            "match_data_elements": {"C-6"},
            "get_data_element": {"OP-C02"},
            "list_classification_schemes": {"OP-C13"},
        }

        for name, ids in stated.items():
            found = set(re.findall(r"\bOP-[A-Z]\d+\b|\bC-\d+\b", tools[name].description))
            self.assertLessEqual(ids, found, name)

    def test_matching_tools_expose_the_same_filters_without_promising_status_checks(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        for tool in ("match_data_elements", "harmonize_data_dictionary"):
            with self.subTest(tool=tool):
                schema = tools[tool].input_schema
                filters = schema["properties"]["filters"]
                ref = next(option["$ref"] for option in filters["anyOf"] if "$ref" in option)
                self.assertEqual(ref, "#/$defs/MatchFilters")
                self.assertEqual(
                    set(schema["$defs"]["MatchFilters"]["properties"]),
                    {
                        "context",
                        "workflowStatus",
                        "registrationStatus",
                        "valueDomainType",
                        "classificationScheme",
                    },
                )
                self.assertEqual(
                    filters["description"],
                    "Filters sent to caDSR CDE Match. workflowStatus and registrationStatus "
                    "are passed unchanged as match headers; the server does not check returned "
                    "statuses against them. Leave unset for no filter.",
                )

    def test_expand_value_set_refuses_another_terminology_as_an_invalid_request(self, _):
        failed, result = self.call("expand_value_set", terminology="other", valueSet="C85492")

        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "invalid_request")
        self.assertEqual(result["error"]["details"]["parameter"], "terminology")

    def test_parameters_the_platform_does_not_serve_yet_name_their_requirement(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        requirements = {
            ("get_data_element", "longName"): "OP-C02",
            ("get_concept_for_permissible_value", "permissibleValueId"): "OP-C10",
            ("match_data_elements", "modelVariant"): "C-6",
            ("match_data_elements", "similarityThreshold"): "C-6",
            ("get_form", "keyword"): "Form/query",
        }
        for (tool, name), requirement in requirements.items():
            text = tools[tool].input_schema["properties"][name]["description"]
            self.assertIn(requirement, text, (tool, name))
            self.assertIn("leave unset", text.lower(), (tool, name))

    def test_a_value_off_a_stated_form_is_the_invalid_request_error_record(self, _):
        failed, result = self.call("get_form", publicId="0")

        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "invalid_request")
        self.assertEqual(result["error"]["details"]["parameter"], "publicId")

    def test_quickstart_lists_exactly_the_public_tools(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        # The names in backticks that start the rows of the generated table.
        names = set(re.findall(r"^\| `(\w+)` \|", section(QUICKSTART, "MCP Tools"), flags=re.M))

        self.assertEqual(names, set(tools))

    def test_the_specification_states_every_served_default(self, _):
        for tool in self.session(lambda client: client.list_tools()).tools:
            properties = tool.input_schema["properties"]
            served = {
                name: schema["default"]
                for name, schema in properties.items()
                if schema.get("default") is not None
            }
            with self.subTest(tool=tool.name):
                self.assertEqual(served, _defaults(TOOLS[tool.name]))

    def test_optional_arguments_have_the_documented_defaults(self, _):
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}

        def defaults(tool):
            properties = tools[tool].input_schema["properties"]
            return {name: spec["default"] for name, spec in properties.items() if "default" in spec}

        self.assertEqual(
            defaults("search_concepts"),
            {
                "query": None,
                "release": None,
                "limit": 10,
                "mode": "lexical",
                "cursor": None,
                "retired": "include",
                "property": None,
                "propertyValue": None,
                "subset": None,
            },
        )
        self.assertEqual(defaults("get_concept"), {"release": None, "include": None})
        self.assertEqual(
            defaults("get_concept_neighborhood"),
            {
                "release": None,
                "depth": 2,
                "maxNodes": 200,
                "maxEdges": 1000,
                "budgetPerKind": None,
                "kinds": None,
                "includeNegative": False,
            },
        )

    def test_resources_and_templates_are_registered_as_documented_json(self, _):
        templates = self.session(lambda client: client.list_resource_templates()).resource_templates
        resources = self.session(lambda client: client.list_resources()).resources

        self.assertEqual(len(templates), 5)
        self.assertEqual(
            {str(resource.uri) for resource in resources},
            {"cadsr://registry/release", "cadsr://crosswalk/crdc"},
        )
        self.assertEqual(
            {template.uri_template for template in templates}
            | {str(resource.uri) for resource in resources},
            set(bullet_names(section(QUICKSTART, "MCP Resources"))),
        )
        for template in [*templates, *resources]:
            self.assertEqual(template.mime_type, "application/json")
            self.assertTrue(template.description)

    def test_tools_return_the_service_results(self, _):
        invoke(self.context, "index_codes", ["C3262"])

        is_error, lookup = self.call("get_concept", code="C3262")
        self.assertFalse(is_error)
        self.assertEqual((lookup["code"], lookup["provenance"]["source"]), ("C3262", "evs_rest"))

        _, search = self.call("search_concepts", query="neoplasm", mode="hybrid", limit=1)
        self.assertEqual([hit["concept"]["code"] for hit in search["results"]], ["C3262"])

        _, traversal = self.call("get_concept_neighborhood", code="C3262", depth=1, kinds=["child"])
        self.assertEqual([edge["sourceCode"] for edge in traversal["edges"]], ["C4741"])

        _, info = self.call("resolve_release", terminology="ncit")
        self.assertEqual(
            {key: info[key] for key in ("terminology", "channel", "version", "date")},
            {
                "terminology": "ncit",
                "channel": "monthly",
                "version": "26.06e",
                "date": "2026-06-29",
            },
        )

    def test_release_resources_emit_the_resolver_record_for_the_requested_version(self, _):
        expected = invoke(self.context, "resolve_release", "ncit")
        result = self.read("ncit://release/26.06e")
        self.assertEqual(result["version"], "26.06e")
        self.assertEqual(
            {key: value for key, value in result.items() if key != "provenance"},
            {key: value for key, value in expected.items() if key != "provenance"},
        )
        self.assertEqual(result["provenance"]["release"], expected["provenance"]["release"])

    def test_pinned_resource_reports_its_weekly_channel(self, _):
        self.context.settings = replace(self.settings, release_channel="weekly")
        self.evs.release = release("26.07a", "2026-07-06", channel="weekly")

        report = self.read("ncit://release/26.07a")

        self.assertEqual(report["channel"], "weekly")
        self.assertEqual(report["version"], "26.07a")
        self.assertNotIn("selected_monthly_release", report)

    def test_cli_only_lookup_flags_are_rejected_by_the_public_tool(self, _):
        for flag in ("live_only", "include_raw"):
            with self.subTest(flag):
                failed, result = self.call("get_concept", code="C3262", **{flag: True})
                self.assertTrue(failed)
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], flag)
        self.assertEqual(self.evs.calls, [])

    def test_kind_budget_limits_nodes_through_the_mcp_adapter(self, _):
        self.evs.concepts["C3262"] = dict(self.evs.concepts["C3262"])
        self.evs.concepts["C3262"]["children"] = [
            {"code": "C2", "name": "Two"},
            {"code": "C3", "name": "Three"},
        ]
        complete_graph(self.evs)
        is_error, result = self.call(
            "get_concept_neighborhood",
            code="C3262",
            depth=1,
            kinds=["child"],
            budgetPerKind=1,
        )
        self.assertFalse(is_error)
        self.assertEqual([node["code"] for node in result["nodes"]], ["C3262", "C2"])
        self.assertEqual(result["truncation"]["bound"], "kind_budget")

    def test_every_tool_argument_shapes_the_result(self, _):
        invoke(self.context, "index_codes", ["C3262", "C4741"])
        arguments = {"query": "neoplasm", "mode": "semantic"}
        is_error, search = self.call("search_concepts", **arguments)
        self.assertEqual((is_error, len(search["results"])), (False, 2))
        _, search = self.call("search_concepts", limit=1, **arguments)
        self.assertEqual(len(search["results"]), 1)
        _, walk = self.call(
            "get_concept_neighborhood",
            code="C3262",
            depth=1,
            kinds=["role", "inverseRole"],
            maxEdges=1,
        )
        self.assertEqual(len(walk["edges"]), 1)
        self.assertEqual(walk["truncation"]["bound"], "edges")
        self.assertEqual(walk["truncation"]["limit"], 1)

    def test_get_concept_does_not_fall_back_to_an_index(self, _):
        invoke(self.context, "index_codes", ["C3262"])
        self.evs.errors = {"get_concept": UpstreamUnavailableError("down")}
        is_error, failed = self.call("get_concept", code="C3262")
        self.assertEqual((is_error, failed["error"]["code"]), (True, "upstream_unavailable"))

    def test_error_envelopes_are_flagged_as_protocol_errors(self, _):
        failures = (
            ("not_found", "get_concept", {"code": "C999"}),
            ("invalid_request", "get_concept", {"code": "../bad"}),
            ("capability_unavailable", "search_concepts", {"query": "tumor", "mode": "semantic"}),
            ("not_found", "get_concept_neighborhood", {"code": "C999"}),
        )
        for code, tool, arguments in failures:
            with self.subTest(tool=tool, code=code):
                is_error, envelope = self.call(tool, **arguments)
                self.assertTrue(is_error)
                self.assertEqual(envelope["error"]["code"], code)
                self.assertTrue(envelope["error"]["message"])

        invoke(self.context, "index_codes", ["C3262"])
        (self.settings.data_dir / STORE_NAME).write_bytes(b"not a database" * 100)
        is_error, envelope = self.call("search_concepts", query="tumor", mode="hybrid")
        self.assertTrue(is_error)
        self.assertEqual(envelope["error"]["code"], "internal_error")

    def test_an_error_is_the_error_record_as_structured_content_and_as_text(self, _):
        result = self.session(lambda client: client.call_tool("get_concept", pinned(code="C999")))

        self.assertTrue(result.is_error)
        self.assertEqual(set(result.structured_content), {"error"})
        self.assertEqual(result.structured_content, json.loads(result.content[0].text))

    def test_the_error_record_returns_the_correlation_identifier_of_the_call(self, _):
        def failing_lookup(meta):
            return self.session(
                lambda client: client.call_tool("get_concept", pinned(code="C999"), meta=meta)
            ).structured_content["error"]["correlationId"]

        self.assertEqual(failing_lookup({"correlationId": "caller-42"}), "caller-42")
        first, second = failing_lookup(None), failing_lookup({})
        self.assertTrue(first)
        self.assertNotEqual(first, second)

    def test_every_tool_that_can_fail_honours_the_correlation_identifier(self, _):
        calls = {
            "search_concepts": pinned(query="tumor", mode="semantic"),
            "get_concept_neighborhood": pinned(code="C999"),
        }
        for tool, arguments in calls.items():
            with self.subTest(tool):
                result = self.session(
                    lambda client, tool=tool, arguments=arguments: client.call_tool(
                        tool, arguments, meta={"correlationId": "c-1"}
                    )
                )

                self.assertTrue(result.is_error)
                self.assertEqual(result.structured_content["error"]["correlationId"], "c-1")

    def test_every_item_of_a_tool_result_carries_the_correlation_identifier_of_the_call(self, _):
        invoke(self.context, "index_codes", ["C3262"])
        calls = {
            "get_concept": pinned(code="C3262"),
            "search_concepts": pinned(query="neoplasm", mode="semantic"),
            "get_concept_neighborhood": pinned(code="C3262", depth=1),
        }

        def provenances(content):
            nodes = content.get("nodes", []) + content.get("edges", [])
            concepts = [hit["concept"] for hit in content.get("results", [])]
            return [item["provenance"] for item in (nodes or concepts or [content])]

        for tool, arguments in calls.items():
            with self.subTest(tool):
                result = self.session(
                    lambda client, tool=tool, arguments=arguments: client.call_tool(
                        tool, arguments, meta={"correlationId": "c-7"}
                    )
                )

                found = provenances(json.loads(result.content[0].text))
                self.assertTrue(found)
                self.assertEqual({each["correlationId"] for each in found}, {"c-7"})

    def test_no_tool_offers_the_raw_payload_and_no_result_carries_it(self, _):
        invoke(self.context, "index_codes", ["C3262"])
        tools = self.session(lambda client: client.list_tools()).tools

        for tool in tools:
            self.assertNotIn("include_raw", tool.input_schema.get("properties", {}), tool.name)
        _, lookup = self.call("get_concept", code="C3262")
        _, search = self.call("search_concepts", query="neoplasm", mode="semantic")
        self.assertNotIn("raw", lookup)
        self.assertNotIn("raw", search["results"][0]["concept"])

    def test_an_unavailable_release_resource_names_the_next_discovery_step(self, _):
        self.context.settings = replace(self.settings, release_channel="weekly")
        self.evs.release = release("26.07a", "2026-07-06", channel="weekly")

        with self.assertRaises(MCPError) as raised:
            self.read("ncit://release/99.99z")

        error = json.loads(str(raised.exception))["error"]
        self.assertEqual(error["code"], "release_not_available")
        self.assertIn("resolve_release", error["message"])
        self.assertTrue(error["correlationId"])
        self.assertEqual(error["details"], {"requested": "99.99z", "source": "evs"})

    def failing_read_ids(self, uri):
        """The correlation identifier of a failing resource read, and those it opened."""

        opened = []

        @contextmanager
        def spy(*arguments):
            with correlated(*arguments) as value:
                opened.append(value)
                yield value

        with patch("nci_sip_mcp.audit.correlated", spy), self.assertRaises(MCPError) as raised:
            self.read(uri)
        return json.loads(str(raised.exception))["error"]["correlationId"], opened

    def test_each_resource_read_runs_under_one_correlation_identifier(self, _):
        invoke(self.context, "index_codes", ["C3262"])
        for uri in (
            "ncit://concept/26.06e/C999",
            "ncit://release/99.99z",
            "ncit://index/manifest/99.99z",
        ):
            with self.subTest(uri):
                identifier, opened = self.failing_read_ids(uri)

                self.assertEqual(opened, [identifier])

    def test_concept_resource_does_not_fall_back_to_the_sample_index(self, _):
        invoke(self.context, "index_codes", ["C3262"])

        result = self.read("ncit://concept/26.06e/C3262")
        self.assertEqual(result["provenance"]["servedBy"], "live")
        self.assertNotIn("raw", result)
        self.evs.errors = {"get_concept": UpstreamUnavailableError("down")}
        with self.assertRaises(MCPError) as raised:
            self.read("ncit://concept/26.06e/C3262")
        self.assertEqual(json.loads(str(raised.exception))["error"]["code"], "upstream_unavailable")

    def test_resource_failures_are_protocol_errors_carrying_the_envelope(self, _):
        invoke(self.context, "index_codes", ["C3262"])
        failures = {
            "ncit://concept/26.06e/C999": {"code": "not_found"},
            "ncit://release/99.99z": {"code": "release_not_available"},
            "ncit://index/manifest/99.99z": {
                "code": "release_mismatch",
                "details": {"requested": "99.99z", "served": ["26.06e"], "source": "index"},
            },
        }
        for uri, expected in failures.items():
            with self.subTest(uri):
                with self.assertRaises(MCPError) as raised:
                    self.read(uri)
                error = json.loads(str(raised.exception))["error"]
                self.assertEqual({key: error[key] for key in expected}, expected)

        self.evs.errors = {"get_terminologies": UpstreamUnavailableError("down")}
        with self.assertRaises(MCPError) as raised:
            self.read("ncit://release/26.06e")
        envelope = json.loads(str(raised.exception))
        self.assertEqual(
            (envelope["error"]["code"], envelope["error"]["message"]),
            ("upstream_unavailable", "down. Retry later."),
        )

        (self.settings.data_dir / STORE_NAME).write_bytes(b"not a database" * 100)
        for uri in ("ncit://index/manifest/26.06e",):
            with self.subTest(uri):
                with self.assertRaises(MCPError) as raised:
                    self.read(uri)
                self.assertEqual(
                    json.loads(str(raised.exception))["error"]["code"], "internal_error"
                )


if __name__ == "__main__":
    unittest.main()
