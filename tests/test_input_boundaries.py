"""Given untrusted MCP inputs, both transports enforce bounds before content requests."""

import asyncio
import hashlib
import json
import logging
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import yaml
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError
from mcp.types import METHOD_NOT_FOUND, EmptyResult, SubscribeRequest, SubscribeRequestParams

from fakes import FakeResponse, captured, cde_response, data_element, records, terminology_row
from nci_sip_mcp.cadsr import CaDSRClient
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.traffic_identity import product_user_agent
from test_cadsr_client import reply
from test_http_client import ServerTestCase
from test_release_selection import initialize_http
from test_server import ServerFixture
from test_transport import http_app

FIXTURE = json.loads((Path(__file__).parent / "fixtures/cadsr-longest-question.json").read_text())
EXPECTED = {
    "search_concepts": {"query": 1000, "property": 1000, "propertyValue": 1000, "subset": 1000},
    "get_data_element": {"questionText": 2000},
    "match_data_elements": {
        "entities[].name": 2000,
        "entities[].userTip": 2000,
        "entities[].permissibleValues[]": 2000,
        "filters.context": 1000,
        "filters.workflowStatus": 1000,
        "filters.registrationStatus": 1000,
        "filters.valueDomainType": 1000,
    },
    "match_value_meanings": {"values[]": 2000},
    "ground_value": {"text": 2000},
    "harmonize_data_dictionary": {
        "columns[].name": 10000,
        "columns[].description": 10000,
        "columns[].sampleValues[]": 10000,
        "filters.context": 1000,
        "filters.workflowStatus": 1000,
        "filters.registrationStatus": 1000,
        "filters.valueDomainType": 1000,
    },
}
# Identifiers have one maximum for all tools (A7.6).
IDENTIFIERS = {
    "expand_cohort": ("conceptCode", "release"),
    "expand_value_set": ("terminology", "release", "code", "valueSet"),
    "find_data_elements_for_concept": ("conceptCode", "terminology", "release"),
    "get_code_map": ("dataElementId",),
    "get_concept": ("terminology", "code", "release"),
    "get_concept_for_permissible_value": (
        "permissibleValueId",
        "dataElementId",
        "release",
        "version",
    ),
    "get_concept_hierarchy": ("terminology", "code", "release"),
    "get_concept_mappings": ("terminology", "code", "release", "targetTerminology"),
    "get_concept_neighborhood": ("terminology", "code", "release"),
    "get_concept_subsets": ("terminology", "code", "release"),
    "get_concepts": ("terminology", "codes[]", "release"),
    "get_data_element": ("publicId", "version"),
    "get_form": ("publicId", "version"),
    "get_permissible_value": ("permissibleValueId",),
    "ground_value": ("conceptCode", "commons", "release"),
    "harmonize_data_dictionary": (
        "filters.classificationScheme.publicId",
        "filters.classificationScheme.version",
    ),
    "list_mapset_entries": ("mapsetCode",),
    "list_relationships": ("terminology", "release"),
    "match_data_elements": (
        "filters.classificationScheme.publicId",
        "filters.classificationScheme.version",
    ),
    "match_value_meanings": ("terminologyScope[]",),
    "resolve_release": ("terminology",),
    "resolve_retired_code": ("terminology", "code", "release"),
    "resolve_stored_value": ("conceptCode", "commons", "release", "dataElementId"),
    "search_concepts": ("terminology", "release"),
}


def lengths(node, definitions, path=""):
    if "$ref" in node:
        return lengths(definitions[node["$ref"].split("/")[-1]], definitions, path)
    found = {path: node["maxLength"]} if "maxLength" in node else {}
    for branch in node.get("anyOf", []):
        found.update(lengths(branch, definitions, path))
    for name, child in node.get("properties", {}).items():
        found.update(lengths(child, definitions, f"{path}.{name}".lstrip(".")))
    if "items" in node:
        found.update(lengths(node["items"], definitions, path + "[]"))
    return found


def maxima(tools):
    return {(tool, path): value for tool, fields in tools.items() for path, value in fields.items()}


def field_nodes(node, definitions, path=""):
    if "$ref" in node:
        yield from field_nodes(definitions[node["$ref"].split("/")[-1]], definitions, path)
    yield path, node
    for branch in node.get("anyOf", []):
        yield from field_nodes(branch, definitions, path)
    for name, child in node.get("properties", {}).items():
        yield from field_nodes(child, definitions, f"{path}.{name}".lstrip("."))
    if "items" in node:
        yield from field_nodes(node["items"], definitions, path + "[]")


def text_descriptions(schema, fields):
    for path, node in field_nodes(schema, schema.get("$defs", {})):
        # Select the contractual schema locations, not whether their guidance survived.
        if path in fields and node.get("type") != "null":
            yield path, node


def digest(text):
    """The audit's name for a text it does not write: the hash of its JSON form."""
    return json.dumps(
        {"sha256": hashlib.sha256(json.dumps(text).encode()).hexdigest()}, separators=(",", ":")
    )


class EchoedNameTest(ServerFixture):
    """A refusal shows which name is meant, not all of a name as long as the request."""

    LONG = "z" * 100_000

    def refusal(self, request):
        """The whole answer to `request(client)`, as it is sent."""

        async def interaction(client):
            try:
                return (await request(client)).model_dump_json(by_alias=True)
            except MCPError as error:
                return error.error.model_dump_json()

        return self.session(interaction)

    def test_a_refusal_repeats_at_most_the_start_of_a_name_the_caller_chose(self):
        arguments = {"terminology": "ncit", "release": "26.06e", "code": "C3262"}
        many = {f"{number}{'z' * 200}": "1" for number in range(500)}
        for place, request in (
            ("argument", lambda c: c.call_tool("get_concept", arguments | {self.LONG: 1})),
            ("tool", lambda c: c.call_tool(self.LONG, {})),
            ("prompt", lambda c: c.get_prompt(self.LONG, {})),
            ("prompt argument", lambda c: c.get_prompt("protocol_authoring", {self.LONG: "1"})),
            ("prompt arguments", lambda c: c.get_prompt("protocol_authoring", many)),
        ):
            with self.subTest(place=place):
                answer = self.refusal(request)
                self.assertIn("z" * 200, answer)
                self.assertLess(len(answer), 2_000)

    def test_a_name_is_repeated_whole_up_to_256_characters_and_marked_when_cut(self):
        arguments = {"terminology": "ncit", "release": "26.06e", "code": "C3262"}
        for name, repeated in (("z" * 256, "z" * 256), ("z" * 257, "z" * 256 + "…")):
            with self.subTest(length=len(name)):
                answer = self.refusal(
                    lambda c, name=name: c.call_tool("get_concept", arguments | {name: 1})
                )
                error = json.loads(answer)["structuredContent"]["error"]
                self.assertEqual(error["details"]["parameter"], repeated)

    def test_a_resource_uri_longer_than_any_resource_has_is_refused_without_repeating_it(self):
        for prefix, resource in (
            ("ncit://concept/26.06e/C", "concept_resource"),
            ("ncit://nothing/", digest("ncit://nothing/" + self.LONG)),
        ):
            with self.subTest(prefix=prefix), captured() as stream:
                answer = self.refusal(lambda c, prefix=prefix: c.read_resource(prefix + self.LONG))
                record = json.loads(json.loads(answer)["message"])["error"]
                self.assertEqual(record["code"], "invalid_request")
                self.assertEqual(record["details"]["parameter"], "uri")
                self.assertNotIn("zz", answer + stream.getvalue())
                (completion,), (failure,) = records(stream), records(stream, "call_failed")
                self.assertIn(resource, completion["tool"])
                self.assertEqual(failure["tool"], completion["tool"])
                self.assertIn("2,048", record["message"])
                self.assertEqual(
                    (completion["responseCode"], completion["correlationId"]),
                    ("invalid_request", record["correlationId"]),
                )
                self.assertEqual(
                    completion["parameters"],
                    {digest("uri"): {"sha256": json.loads(digest(prefix + self.LONG))["sha256"]}},
                )
        self.assertEqual(self.evs.calls, [])

    def test_the_uri_limit_counts_only_longer_uris_of_a_resource_read(self):
        prefix = "ncit://concept/26.06e/C"
        for length, refused in ((2048, "code"), (2049, "uri")):
            with self.subTest(length=length):
                uri = prefix + "1" * (length - len(prefix))
                answer = json.loads(self.refusal(lambda c, uri=uri: c.read_resource(uri)))
                error = json.loads(answer["message"])["error"]
                self.assertEqual(error["details"]["parameter"], refused)
        subscribe = SubscribeRequest(params=SubscribeRequestParams(uri=prefix + self.LONG))
        answer = self.refusal(lambda c: c.session.send_request(subscribe, EmptyResult))
        self.assertEqual(json.loads(answer)["code"], METHOD_NOT_FOUND)
        self.assertEqual(self.evs.calls, [])

    def test_a_resource_identifier_beyond_its_limit_never_reaches_evs(self):
        answer = self.refusal(lambda c: c.read_resource("ncit://concept/26.06e/C" + "1" * 256))
        self.assertEqual(self.evs.calls, [])
        error = json.loads(json.loads(answer)["message"])["error"]
        self.assertEqual(
            (error["code"], error["details"]["parameter"]), ("invalid_request", "code")
        )

    def test_the_longest_identifiers_a_resource_can_name_are_not_too_long_a_uri(self):
        # Each of the two identifiers may have 256 characters, each sent as three.
        release, code = "2" * 256, "C" + "1" * 255
        encoded = ("".join(f"%{ord(char):x}" for char in text) for text in (release, code))
        self.refusal(lambda c: c.read_resource("ncit://concept/" + "/".join(encoded)))
        self.assertEqual(self.evs.calls, [("get_concept", f"ncit_{release}", code)])


class InputBoundaryTest(ServerFixture, ServerTestCase):
    def test_malformed_tool_envelopes_keep_protocol_rejection_and_argument_privacy(self):
        envelopes = (
            {},
            {"params": None},
            {"params": {"name": None, "arguments": {}}},
            {"params": {"name": None, "arguments": {"release": "private-release-canary"}}},
        )

        async def scenario():
            async with http_app(self.settings, self.context) as client:
                headers = await initialize_http(client)
                answers = []
                for number, envelope in enumerate(envelopes, 2):
                    response = await client.post(
                        "/mcp",
                        headers=headers,
                        json={"jsonrpc": "2.0", "id": number, "method": "tools/call"} | envelope,
                    )
                    response.raise_for_status()
                    answers.append(response.json())
                return answers

        logging.disable(logging.NOTSET)
        with (
            patch("nci_sip_mcp.server.configure_logging"),
            self.assertLogs("nci_sip_mcp.audit", level="INFO") as captured,
        ):
            answers = asyncio.run(scenario())
        self.assertEqual(len(captured.records), len(envelopes))
        for answer in answers:
            self.assertIn("error", answer)
            self.assertEqual(answer["error"]["code"], -32602)
        self.assertNotIn("private-release-canary", "\n".join(captured.output))
        self.assertEqual(self.evs.calls, [])

    def test_optional_text_branch_without_original_guidance_starts_with_the_limit(self):
        listing = self.session(lambda client: client.list_tools())
        schema = next(t.input_schema for t in listing.tools if t.name == "get_data_element")
        branch = next(
            n for n in schema["properties"]["questionText"]["anyOf"] if n.get("type") == "string"
        )
        self.assertEqual(
            branch["description"],
            "At most 2000 Unicode code points per text value; longer input "
            "is refused with invalid_request before upstream or index work, never shortened."
            " URL-carried text also has a separate 7,000-byte encoded request-target "
            "ceiling, including filters and pins; for caDSR this is conservative "
            "server policy, not measured capacity.",
        )

    def upstream(self, *responses):
        server = self.serve(*responses)
        self.settings = replace(self.settings, cadsr_base_url=server.url, cadsr_ftp_url=server.url)
        self.context.settings = self.settings
        self.context.cadsr = CaDSRClient(self.settings, user_agent=product_user_agent())
        return server

    def exchange(self, transport, calls):
        async def http():
            async with http_app(self.settings, self.context) as client:
                headers = await initialize_http(client)
                answers = []
                for number, params in enumerate(calls, 2):
                    message = {
                        "jsonrpc": "2.0",
                        "id": number,
                        "method": "tools/call",
                        "params": params,
                    }
                    response = await client.post("/mcp", headers=headers, json=message)
                    response.raise_for_status()
                    answers.append(response.json()["result"])
                return answers

        async def stdio(log):
            server = StdioServerParameters(
                command=sys.executable,
                args=["-c", "from nci_sip_mcp.cli import main; raise SystemExit(main())", "serve"],
                env={
                    "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
                    "NCI_SIP_CADSR_BASE_URL": self.settings.cadsr_base_url,
                    "NCI_SIP_CADSR_FTP_URL": self.settings.cadsr_ftp_url,
                },
            )
            async with Client(stdio_client(server, errlog=log)) as client:
                answers = []
                for item in calls:
                    # The SDK call_tool serializer drops explicit null metadata. Raw dispatch
                    # preserves the wire input being tested, after the real SDK handshake.
                    wire = {"method": "tools/call", "params": item}
                    options = {}
                    client.session._stamp(wire, options)
                    answer = await client.session._dispatcher.send_raw_request(
                        "tools/call", wire["params"], options
                    )
                    answers.append(answer)
                return answers

        if transport == "stdio":
            with tempfile.TemporaryFile(mode="w+") as log:
                answers = asyncio.run(stdio(log))
                log.seek(0)
                return answers, [json.loads(line) for line in log if line.startswith("{")]
        logging.disable(logging.NOTSET)
        with (
            patch("nci_sip_mcp.server.configure_logging"),
            self.assertLogs("nci_sip_mcp.audit", level="INFO") as captured,
        ):
            answers = asyncio.run(http())
        return answers, [record.structured for record in captured.records]

    def request(self, **arguments):
        return {"name": "get_data_element", "arguments": {"version": "1"} | arguments}

    def assert_invalid(self, answer, parameter):
        self.assertTrue(answer["isError"], answer)
        self.assertEqual(json.loads(answer["content"][0]["text"]), answer["structuredContent"])
        error = answer["structuredContent"]["error"]
        self.assertEqual(error["code"], "invalid_request")
        self.assertEqual(error["details"]["parameter"], parameter)
        self.assertRegex(error["correlationId"], r"^[A-Za-z0-9._:-]{1,128}$")
        return error

    def assert_correlation_omission(self, answer):
        # The private error hint only, never the rejected value.
        self.assertEqual(answer.get("_meta"), {"ttlMs": 0, "cacheScope": "private"})
        for item in answer["content"]:
            self.assertNotIn("_meta", item)
            self.assertNotIn("annotations", item)

    def test_stdio_correlation_refusal_hashes_unknown_tool_in_both_audit_records(self):
        upstream = self.upstream()
        visible = "get_data_element"
        unknown = "unlisted-tool-canary"
        digest = hashlib.sha256(json.dumps(unknown).encode("utf-8")).hexdigest()
        unknown_identity = json.dumps({"sha256": digest}, separators=(",", ":"))
        calls = [
            {"name": name, "arguments": {}, "_meta": {"correlationId": ""}}
            for name in (visible, unknown)
        ]

        answers, logs = self.exchange("stdio", calls)

        expected = []
        for answer, identity in zip(answers, (visible, unknown_identity), strict=True):
            error = self.assert_invalid(answer, "_meta.correlationId")
            self.assert_correlation_omission(answer)
            correlation = error["correlationId"]
            expected.extend(
                [
                    (correlation, "call_failed", "WARNING", "invalid_request", identity),
                    (correlation, "call_completed", "INFO", "invalid_request", identity),
                ]
            )
        self.assertCountEqual(
            [
                (row["correlationId"], row["event"], row["level"], row["responseCode"], row["tool"])
                for row in logs
                if row["event"] in {"call_failed", "call_completed"}
            ],
            expected,
        )
        self.assertNotIn(unknown, json.dumps([*logs, *answers]))
        self.assertEqual(upstream.seen, [])

    def test_malformed_correlation_is_private_and_valid_128_reaches_the_wire(self):
        for transport in ("http", "stdio"):
            server = self.upstream(reply({"DataElement": data_element("6148373", version="1")}))
            ids = ["", {"rejected-marker": 7}, "rejected-" + "x" * 129]
            ids.extend(["rejected-\r\nheader", "rejected-😀", "a._:-" + "x" * 123])
            calls = [
                self.request(publicId="6148373") | {"_meta": {"correlationId": cid}} for cid in ids
            ]
            answers, logs = self.exchange(transport, calls)
            completed = [row for row in logs if row["event"] == "call_completed"]
            self.assertEqual(len(completed), 6)
            for answer, audit in zip(answers[:-1], completed[:-1], strict=True):
                error = self.assert_invalid(answer, "_meta.correlationId")
                self.assertEqual(
                    error["details"]["reason"],
                    "Use 1 to 128 characters from A-Z, a-z, 0-9, dot, underscore, colon or hyphen",
                )
                self.assert_correlation_omission(answer)
                self.assertEqual(audit["correlationId"], error["correlationId"])
                self.assertEqual(
                    (audit["responseCode"], audit["outboundRequests"]), ("invalid_request", 0)
                )
            self.assertNotIn("rejected-", json.dumps(logs + answers, ensure_ascii=False))
            self.assertFalse(answers[-1]["isError"])
            self.assertEqual(answers[-1]["structuredContent"]["publicId"], "6148373")
            self.assertEqual(server.seen[0][1]["x-correlation-id"], ids[-1])
            self.assertEqual(completed[-1]["correlationId"], ids[-1])
            self.assertEqual(len(server.seen), 1)

    def test_explicit_null_correlation_is_not_missing(self):
        for transport in ("http", "stdio"):
            with self.subTest(transport=transport):
                server = self.upstream(reply({"DataElement": data_element(version="1")}))
                answers, _ = self.exchange(
                    transport, [self.request(publicId="123") | {"_meta": {"correlationId": None}}]
                )
                self.assert_invalid(answers[0], "_meta.correlationId")
                self.assert_correlation_omission(answers[0])
                self.assertEqual(server.seen, [])

    def test_question_maximum_passes_unchanged_and_plus_one_never_reaches_cadsr(self):
        for transport in ("http", "stdio"):
            server = self.upstream(
                reply({"DataElements": [{"publicId": "123", "version": "1"}]}),
                reply({"DataElement": data_element(version="1")}),
            )
            answers, _ = self.exchange(
                transport, [self.request(questionText="q" * size) for size in (2000, 2001)]
            )
            self.assertFalse(answers[0]["isError"], answers[0])
            self.assertEqual(answers[0]["structuredContent"]["publicId"], "123")
            self.assert_invalid(answers[1], "questionText")
            self.assertEqual(
                parse_qs(urlsplit(server.seen[0][0]).query)["documentText"], ["q" * 2000]
            )
            self.assertEqual(len(server.seen), 2)

    def test_observed_export_question_resolves_through_local_cadsr_http(self):
        text = FIXTURE["questionText"]
        self.assertEqual(len(text), 1011)
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), FIXTURE["question_sha256"])
        server = self.upstream(
            reply({"DataElements": [{"publicId": "6148373", "version": "1"}]}),
            reply({"DataElement": data_element("6148373", version="1")}),
        )
        answers, _ = self.exchange("http", [self.request(questionText=text)])
        self.assertFalse(answers[0]["isError"], answers[0])
        self.assertEqual(answers[0]["structuredContent"]["publicId"], "6148373")
        self.assertEqual(parse_qs(urlsplit(server.seen[0][0]).query)["documentText"], [text])
        self.assertEqual(server.seen[1][0], "/NCIAPI/1.0/api/DataElement/6148373?version=1")

    def test_supplementary_text_within_semantic_limit_exceeds_encoded_target(self):
        text = "😀" * 1000
        self.assertLessEqual(len(text), 2000)
        self.assertGreater(len(urlencode({"documentText": text}).encode()), 7000)
        for transport in ("http", "stdio"):
            server = self.upstream()
            answers, _ = self.exchange(transport, [self.request(questionText=text)])
            error = self.assert_invalid(answers[0], "questionText")
            self.assertRegex(error["details"]["reason"], r"Encoded request target is 12\d+ bytes")
            self.assertEqual(server.seen, [])

    def test_grounding_accounts_for_the_pinned_release_and_page_size_before_evs(self):
        # 108 fixed bytes for the pinned path and pageSize=10, plus the encoded term.
        self.context.evs = EVSClient("https://evs.invalid", user_agent=product_user_agent())
        text = "😀" * 574 + "x" * 5

        with patch(
            "nci_sip_mcp.http_client._open",
            return_value=FakeResponse(json.dumps([terminology_row()]).encode()),
        ) as opened:
            failed, result = self.call("ground_value", text=text, release="26.06e")

        self.assertTrue(failed, result)
        self.assertEqual(result["error"]["code"], "invalid_request")
        self.assertEqual(result["error"]["details"]["parameter"], "text")
        self.assertIn("7001 bytes", result["error"]["details"]["reason"])
        self.assertEqual(opened.call_count, 0)

    def test_every_specified_scalar_has_its_concrete_public_schema_maximum(self):
        spec = yaml.safe_load((Path(__file__).parents[1] / "spec/tools.yaml").read_text())
        declared = {
            name: {path: value["maxLength"] for path, value in tool["text_limits"].items()}
            for name, tool in spec.items()
            if "text_limits" in tool
        }
        self.assertEqual(declared, EXPECTED)
        listing = self.session(lambda client: client.list_tools())
        schemas = {
            tool.name: lengths(tool.input_schema, tool.input_schema.get("$defs", {}))
            for tool in listing.tools
        }
        identifiers = {(tool, path): 256 for tool, paths in IDENTIFIERS.items() for path in paths}
        self.assertEqual(maxima(schemas), {**maxima(EXPECTED), **identifiers})

    def test_every_list_argument_publishes_a_maximum_number_of_items(self):
        listing = self.session(lambda client: client.list_tools())
        found = {
            (tool.name, path): node.get("maxItems")
            for tool in listing.tools
            for path, node in field_nodes(tool.input_schema, tool.input_schema.get("$defs", {}))
            if node.get("type") == "array"
        }
        self.assertEqual(found["get_concept", "include"], 1000)
        self.assertEqual([field for field, maximum in found.items() if maximum is None], [])

    def test_text_descriptions_keep_guidance_and_state_limits_on_fields_branches_and_items(self):
        listing = self.session(lambda client: client.list_tools())
        schemas = {tool.name: tool.input_schema for tool in listing.tools}
        self.assertIn(
            "The preferred question text of the data element",
            schemas["get_data_element"]["properties"]["questionText"]["description"],
        )
        for name, fields in EXPECTED.items():
            schema = schemas[name]
            for path, node in text_descriptions(schema, fields):
                with self.subTest(tool=name, path=path, type=node.get("type")):
                    description = node["description"]
                    self.assertIn(
                        f"At most {fields[path]} Unicode code points per text value",
                        description,
                    )
                    self.assertIn(
                        "refused with invalid_request before upstream or index work, "
                        "never shortened.",
                        description,
                    )
                    if path in {"query", "questionText"}:
                        self.assertIn(
                            "separate 7,000-byte encoded request-target ceiling, "
                            "including filters and pins",
                            description,
                        )
                        policy = (
                            "for caDSR this is conservative server policy, not measured capacity."
                        )
                        self.assertIn(policy, description)

    def test_cohort_arguments_refuse_coercion_before_any_upstream_or_index_work(self):
        arguments = {
            "conceptCode": "C3262",
            "release": "26.06e",
            "maxDepth": 2,
            "includeNegative": True,
            "maxNodes": 5,
        }
        cases = (("maxDepth", "2"), ("includeNegative", "true"), ("maxNodes", 5.0))
        calls = [
            {"name": "expand_cohort", "arguments": arguments | {field: value}}
            for field, value in cases
        ]
        with patch.object(self.context, "index", wraps=self.context.index) as index:
            answers, _ = self.exchange("http", calls)
            for answer, (field, _) in zip(answers, cases, strict=True):
                with self.subTest(field=field):
                    self.assert_invalid(answer, field)
            self.assertEqual(index.mock_calls, [])
        self.assertEqual(self.evs.calls, [])

    def test_overlong_nested_text_names_its_path_before_any_upstream_or_index_work(self):
        """Given one overlong scalar, when called over MCP, then refuse before doing work."""
        cases = [
            ("ground_value", {"text": "x" * 2001}, "text"),
            ("match_value_meanings", {"values": ["ok", "x" * 2001]}, "values"),
        ]
        cases += [
            (
                "match_data_elements",
                {"entities": [{"name": "ok"}, {"name": "ok", field: value}]},
                f"entities.{field}",
            )
            for field, value in (
                ("name", "x" * 2001),
                ("userTip", "x" * 2001),
                ("permissibleValues", ["ok", "x" * 2001]),
            )
        ]
        cases += [
            (
                "harmonize_data_dictionary",
                {"columns": [{"name": "ok"}, {"name": "ok", field: value}]},
                f"columns.{field}",
            )
            for field, value in (
                ("name", "x" * 10001),
                ("description", "x" * 10001),
                ("sampleValues", ["ok", "x" * 10001]),
            )
        ]
        server = self.upstream()
        calls = [{"name": name, "arguments": arguments} for name, arguments, _ in cases]
        with patch.object(self.context, "index", wraps=self.context.index) as index:
            answers, _ = self.exchange("http", calls)
            for answer, (name, _, path) in zip(answers, cases, strict=True):
                with self.subTest(tool=name, path=path):
                    self.assert_invalid(answer, path)
            self.assertEqual(index.mock_calls, [])
        self.assertEqual(self.evs.calls, [])
        self.assertEqual(server.seen, [])

    def test_maximum_nested_entity_fields_reach_matching_unchanged(self):
        """Given maximum-length fields, when matching over MCP, then send their exact JSON."""
        name, tip, value = (character * 2000 for character in ("é", "t", "v"))
        arguments = {"entities": [{"name": name, "userTip": tip, "permissibleValues": [value]}]}
        for transport in ("http", "stdio"):
            with self.subTest(transport=transport):
                server = self.upstream(reply(cde_response(name)))
                answers, _ = self.exchange(
                    transport,
                    [{"name": "match_data_elements", "arguments": arguments}],
                )
                self.assertFalse(answers[0]["isError"], answers[0])
                self.assertEqual(answers[0]["structuredContent"]["matches"], [])
                self.assertEqual(len(server.seen), 1)
                self.assertEqual(
                    [json.loads(body) for body in server.bodies],
                    [{"entity": name, "entityUserTip": tip, "pvvmData": [{"name": value}]}],
                )

    def test_every_tool_keeps_the_shared_deadline_and_input_refusal_contract(self):
        listing = self.session(lambda client: client.list_tools())
        for tool in listing.tools:
            with self.subTest(tool=tool.name):
                for clause in (
                    "50 s by default, shared across upstream work",
                    "invalid_request before upstream/index work, never shortened",
                    "preserve verified partial results without nextCursor",
                    "truncation.bound is deadline with limit/reached in ms",
                    "before a verified start, upstream_unavailable",
                    "Ask for less depth/fewer kinds or retry",
                ):
                    self.assertIn(clause, tool.description)
