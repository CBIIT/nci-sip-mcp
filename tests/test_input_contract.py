"""Caller-facing input and error contracts exercised through the MCP server."""

import io
import json
from dataclasses import replace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit

from api_limits import Clock
from index_cases import activate_sample
from mcp.shared.exceptions import MCPError

from fakes import FakeResponse, FakeSSIS, captured, concept, records, terminology_row
from nci_sip_mcp.bounds import MAX_TRAVERSAL_REQUESTS
from nci_sip_mcp.context import Context
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.parameters import Terminology
from nci_sip_mcp.registry import OPERATIONS, SPECS, invoke
from nci_sip_mcp.ssis import NCIT_GRAPH
from nci_sip_mcp.traffic_identity import product_user_agent
from test_search_paging import reposition
from test_server import ServerFixture

CONCEPT_CODE_ARGUMENTS = {
    spec.name: argument
    for spec in SPECS
    for argument in ("code", "codes")
    if spec.name
    and argument in {p.name for p in spec.parameters}
    and any(p.name == "terminology" and p.annotation == Terminology for p in spec.parameters)
}


class InputContractTest(ServerFixture):
    def licensed_context(self, key):
        self.settings = replace(
            self.settings,
            evs_base_url="https://example.invalid",
            evs_fhir_base_url="https://example.invalid/fhir",
            evs_license_key=key,
        )
        self.context = Context(
            self.settings,
            evs=EVSClient(
                self.settings.evs_base_url,
                license_key=key,
                max_attempts=1,
                user_agent=product_user_agent(),
            ),
            index=self.context.index,
            embedding_provider=self.context.embedding_provider,
        )

    def test_graph_errors_keep_only_verifiable_release_details(self):
        # Given independently identified graphs, a mismatch reports only a verified release.
        self.context.ssis = FakeSSIS(self.settings)
        for case, (version, served) in enumerate(
            (("unverified returned value", None), ("26.05d", ["26.05d"])), 1
        ):
            with self.subTest(case=case):
                self.context.ssis.graphs[0]["version"] = version
                failed, result = self.call(
                    "find_data_elements_for_concept",
                    conceptCode="C3262",
                    release="26.06e",
                    expandDescendants=True,
                )
                self.assertTrue(failed)
                error = result["error"]
                self.assertEqual(error["code"], "release_mismatch")
                self.assertEqual(
                    error["details"],
                    {"requested": "26.06e", "source": NCIT_GRAPH}
                    | ({"served": served} if served is not None else {"withheld": ["served"]}),
                )
                if served is None:
                    self.assertIn("unavailable", error["message"])
                    self.assertIn("resolve_release", error["message"])
                    self.assertNotIn(version, error["message"])

    def index_error(self, operation):
        if operation == "lookup":
            return invoke(self.context, "lookup", code="C3262")
        if operation == "index_resource":
            with self.assertRaises(MCPError) as raised:
                self.read("ncit://index/manifest/26.06e")
            return json.loads(str(raised.exception))
        return self.call("search_concepts", query="Neoplasm", mode="semantic")[1]

    def test_stored_release_errors_keep_only_verifiable_details(self):
        # Portable operator inputs need not have passed through the MCP build command.
        for case, (version, served) in enumerate(
            (("unverified stored value", None), ("26.05d", ["26.05d"])), 1
        ):
            activate_sample(self.local_index, [concept("C3262", version=version)])
            for operation in ("lookup", "search_concepts", "index_resource"):
                with self.subTest(case=case, operation=operation):
                    error = self.index_error(operation)["error"]
                    self.assertEqual(error["code"], "release_mismatch")
                    self.assertEqual(
                        error["details"],
                        {"requested": "26.06e", "source": "index"}
                        | ({"served": served} if served is not None else {"withheld": ["served"]}),
                    )
                    if served is None:
                        self.assertIn("unavailable", error["message"])
                        self.assertIn("resolve_release", error["message"])
                        self.assertNotIn(version, error["message"])

    def versioned_reply(self, tool, version):
        if tool in ("resolve_stored_value", "ground_value"):
            bodies = [
                [terminology_row()],
                {"code": "NCIt_Maps_To_GDC", "version": version},
            ]
            arguments = {"conceptCode": "C3262", "commons": "GDC", "release": "26.06e"}
            if tool == "ground_value":
                bodies.insert(1, concept("C3262", active=True))
                self.context.ssis = FakeSSIS(self.settings)
        else:
            bodies = [
                {
                    "resourceType": "ValueSet",
                    "url": "http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl?fhir_vs=C1",
                    "title": "ncit",
                    "version": version,
                    "expansion": {"total": 0},
                }
            ]
            arguments = {"valueSet": "C1"}
        with patch(
            "nci_sip_mcp.http_client._open",
            side_effect=[FakeResponse(json.dumps(body).encode()) for body in bodies],
        ):
            return self.call(tool, **arguments)

    def test_content_errors_follow_the_declared_detail_contract(self):
        # Fine-grained and workflow errors use the configured client's credential check.
        key = "26.synthetic"
        self.licensed_context(key)
        for tool in ("resolve_stored_value", "expand_value_set", "ground_value"):
            for case, (version, served) in enumerate(((key, None), ("26.05d", ["26.05d"])), 1):
                with self.subTest(tool=tool, case=case):
                    failed, result = self.versioned_reply(tool, version)
                    self.assertTrue(failed)
                    self.assertEqual(result["error"]["code"], "release_mismatch")
                    self.assertEqual(
                        result["error"]["details"],
                        {"requested": "26.06e", "source": "evs"}
                        | ({"served": served} if served is not None else {"withheld": ["served"]}),
                    )
                    self.assertNotIn(key, json.dumps(result))

    def retry_failure(self, value):
        def opened(request, _timeout):
            raise HTTPError(
                request.full_url,
                503,
                "Unavailable",
                {} if value is None else {"Retry-After": value},
                io.BytesIO(b"{}"),
            )

        return opened

    def test_absent_retry_values_are_distinct_from_received_empty_values(self):
        for case, value in enumerate((None, ""), 1):
            with (
                self.subTest(case=case),
                patch("nci_sip_mcp.http_client._open", side_effect=self.retry_failure(value)),
            ):
                self.licensed_context("configured-key")
                failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn("retryAfter", result["error"]["details"])
                self.assertEqual(
                    result["error"]["details"],
                    {"surface": "evs", "attempts": 1, "status": 503}
                    | ({"withheld": ["retryAfter"]} if value is not None else {}),
                )
                self.assertEqual(
                    "Retry timing is unavailable" in result["error"]["message"], value is not None
                )

    def test_release_errors_keep_only_verifiable_details(self):
        key = "synthetic-licence-key"
        self.settings = replace(self.settings, evs_license_key=key)
        self.context.settings = self.settings
        self.context.evs = EVSClient(
            "https://example.invalid",
            license_key=key,
            max_attempts=1,
            user_agent=product_user_agent(),
        )
        for case, version in enumerate((None, key, {"item": "value"}), 1):
            with self.subTest(case=case):
                response = FakeResponse(
                    json.dumps(concept("C3262", version=version, active=True)).encode()
                )
                with patch("nci_sip_mcp.http_client._open", return_value=response):
                    failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                error = result["error"]
                self.assertEqual(error["code"], "release_mismatch")
                self.assertNotIn("served", error["details"])
                self.assertEqual(error["details"]["withheld"], ["served"])
                self.assertIn("unavailable", error["message"])
                self.assertIn("resolve_release", error["message"])
                self.assertIn(
                    "current release, not the release of the failed response", error["message"]
                )
                self.assertNotIn(key, json.dumps(result))
        response = FakeResponse(
            json.dumps(concept("C3262", version="26.07a", active=True)).encode()
        )
        with patch("nci_sip_mcp.http_client._open", return_value=response):
            failed, result = self.call("get_concept", code="C3262")
        self.assertTrue(failed)
        self.assertEqual(result["error"]["details"]["served"], ["26.07a"])
        listing = json.dumps([terminology_row(version="26.08d")]).encode()
        with patch(
            "nci_sip_mcp.http_client._open",
            side_effect=[FakeResponse(listing), FakeResponse(listing)],
        ):
            failed, current = self.call("resolve_release", terminology="ncit")
        self.assertFalse(failed)
        self.assertEqual(current["version"], "26.08d")

    def test_retry_details_preserve_verified_server_guidance(self):
        key = "synthetic:licence/key"
        encoded = quote(key, safe="")
        # Each header is an independent first refusal, not a sequence of failed trials.
        values = (
            key,
            encoded,
            "Sun, 06 Nov 1994 08:49:37 GMT " + encoded,
            "Sun, 31 Feb 1994 08:49:37 GMT",
            "\uff11\uff15",
            " \t15\t ",
            " Sun, 06 Nov 1994 08:49:37 GMT ",
            "+15",
            "15\n",
        )
        for case, value in enumerate(values, 1):
            with (
                self.subTest(case=case),
                patch("nci_sip_mcp.http_client._open", side_effect=self.retry_failure(value)),
            ):
                self.licensed_context(key)
                failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn("retryAfter", result["error"]["details"])
                self.assertEqual(result["error"]["details"]["withheld"], ["retryAfter"])
                self.assertIn("Retry timing is unavailable", result["error"]["message"])
                self.assertIn("Repeat the original call", result["error"]["message"])
                for hidden in (key, encoded):
                    self.assertNotIn(hidden, json.dumps(result))
        for case, value in enumerate(
            (
                "15",
                "00015",
                "0",
                "Sun, 06 Nov 1994 08:49:37 GMT",
                "Sunday, 06-Nov-94 08:49:37 GMT",
                "Sun Nov  6 08:49:37 1994",
            ),
            1,
        ):
            with (
                self.subTest(valid_case=case),
                patch("nci_sip_mcp.http_client._open", side_effect=self.retry_failure(value)),
            ):
                self.licensed_context(key)
                failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                self.assertEqual(result["error"]["details"]["retryAfter"], value)
                self.assertNotIn("Retry timing is unavailable", result["error"]["message"])

    def test_retry_details_respect_a_configured_value_of_the_declared_form(self):
        key = "77777777"
        for value, details in ((key, {"withheld": ["retryAfter"]}), ("8", {"retryAfter": "8"})):
            with (
                self.subTest(value=value),
                patch("nci_sip_mcp.http_client._open", side_effect=self.retry_failure(value)),
            ):
                self.licensed_context(key)
                failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertEqual(
                    result["error"]["details"],
                    {"surface": "evs", "attempts": 1, "status": 503} | details,
                )
                self.assertEqual(
                    "Retry timing is unavailable" in result["error"]["message"], value == key
                )

    def test_tool_attempt_limit_counts_discovery_retry_and_child_across_origins(self):
        # A synthetic fan-out exercises the common MCP boundary without changing public inputs
        # or depending on any particular producer exceeding its own current call shape.
        self.settings = replace(
            self.settings,
            evs_base_url="https://evs.invalid",
            cadsr_base_url="https://cadsr.invalid/rad",
            evs_retry_backoff_seconds=0.0,
        )
        self.context = Context(
            self.settings,
            index=self.context.index,
            embedding_provider=self.context.embedding_provider,
        )
        spec = OPERATIONS["list_mapsets"]
        wire = []
        # Discovery (including its retry), the catalogue and the entries page use six attempts.
        reads = iter((MAX_TRAVERSAL_REQUESTS - 6, MAX_TRAVERSAL_REQUESTS - 5))
        detail = ("evs.invalid", "/api/v1/mapset/ChEBI")
        page = ("evs.invalid", "/api/v1/mapset/ChEBI/maps")
        replies = {
            ("evs.invalid", "/api/v1/metadata/terminologies"): json.dumps([terminology_row()]),
            ("evs.invalid", "/api/v1/mapset"): "[]",
            (
                "cadsr.invalid",
                "/rad/NCIAPI/1.0/api/DataElements/getCRDCList",
            ): '{"CRDCDataElements":[]}',
            detail: '{"code":"ChEBI","version":"v1"}',
            page: '{"total":0,"maps":[]}',
        }

        def list_mapsets(context: Context):
            resolution = invoke(context, "resolve_release", terminology="ncit")
            self.assertEqual(resolution["version"], "26.06e", resolution)
            catalogue = spec.handler(context)
            for _ in range(next(reads)):
                context.cadsr.get_crdc_list()
            entries = invoke(context, "list_mapset_entries", mapsetCode="ChEBI", limit=1)
            if "error" in entries:
                return entries
            self.assertEqual(entries["entries"], [])
            return catalogue

        def opened(request, _timeout):
            uri = urlsplit(request.full_url)
            key = (uri.hostname, uri.path)
            wire.append(key)
            if len(wire) in (1, MAX_TRAVERSAL_REQUESTS + 1):
                raise HTTPError(request.full_url, 503, "Unavailable", {}, io.BytesIO(b"{}"))
            return FakeResponse(replies[key].encode())

        async def call_twice(client):
            fit = await client.call_tool("list_mapsets", {}, meta={"correlationId": "attempts-fit"})
            self.assertEqual(len(wire), MAX_TRAVERSAL_REQUESTS)
            excess = await client.call_tool(
                "list_mapsets", {}, meta={"correlationId": "attempts-excess"}
            )
            return fit, excess

        with (
            patch.dict(OPERATIONS, {"list_mapsets": replace(spec, handler=list_mapsets)}),
            patch("nci_sip_mcp.http_client._open", side_effect=opened),
            captured() as audit,
        ):
            fit, excess = self.session(call_twice)
        self.assertFalse(fit.is_error, fit.structured_content)
        self.assertEqual(fit.structured_content["mapsets"], [])
        self.assertTrue(excess.is_error, excess.structured_content)
        error = excess.structured_content["error"]
        self.assertEqual(error["code"], "bound_exceeded")
        self.assertEqual(error["correlationId"], "attempts-excess")
        self.assertEqual(
            error["details"],
            {
                "bound": "requests",
                "limit": MAX_TRAVERSAL_REQUESTS,
                "reached": MAX_TRAVERSAL_REQUESTS,
            },
        )
        self.assertEqual(len(wire), 2 * MAX_TRAVERSAL_REQUESTS)
        self.assertEqual(wire[MAX_TRAVERSAL_REQUESTS - 1], page)
        self.assertEqual(wire[-1], detail)
        completions = [
            row
            for row in map(json.loads, audit.getvalue().splitlines())
            if row["event"] == "call_completed"
        ]
        self.assertEqual(
            [(row["tool"], row["correlationId"], row["outboundRequests"]) for row in completions],
            [
                ("list_mapsets", "attempts-fit", MAX_TRAVERSAL_REQUESTS),
                ("list_mapsets", "attempts-excess", MAX_TRAVERSAL_REQUESTS),
            ],
        )

    def test_hierarchy_continuations_keep_the_shared_request_bound(self):
        width = 9_951
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        requests = []

        def opened(request, _timeout):
            requests.append(request.full_url)
            self.assertLessEqual(len(requests), MAX_TRAVERSAL_REQUESTS)
            parts = urlsplit(request.full_url)
            self.assertEqual(parts.path, "/api/v1/concept/ncit_26.06e")
            codes = parse_qs(parts.query)["list"][0].split(",")
            rows = [
                concept(
                    code,
                    active=True,
                    children=[{"code": f"C{i}"} for i in range(2, width + 2)]
                    if code == "C1"
                    else [],
                )
                for code in codes
            ]
            return FakeResponse(json.dumps(rows).encode())

        with patch("nci_sip_mcp.http_client._open", side_effect=opened):
            failed, first = self.call(
                "get_concept_hierarchy", code="C1", direction="child", depth=1, limit=1
            )
            self.assertFalse(failed)
            self.assertEqual([row["code"] for row in first["nodes"]], ["C2"])
            requests.clear()
            failed, result = self.call(
                "get_concept_hierarchy",
                code="C1",
                direction="child",
                depth=1,
                limit=1,
                cursor=reposition(first["nextCursor"], 9_949),
            )
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "bound_exceeded")
        self.assertIn("Hierarchy replay exhausted its request budget", result["error"]["message"])
        self.assertEqual(
            result["error"]["details"],
            {
                "bound": "requests",
                "limit": MAX_TRAVERSAL_REQUESTS,
                "reached": MAX_TRAVERSAL_REQUESTS,
            },
        )
        self.assertEqual(len(requests), MAX_TRAVERSAL_REQUESTS)

    def test_unsupported_codes_are_refused_before_upstream(self):
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        requests = []

        def opened(request, _timeout):
            requests.append(request.full_url)
            return FakeResponse(
                json.dumps(
                    concept("placeholder", terminology="other", version="v1", active=True)
                ).encode()
            )

        with patch("nci_sip_mcp.http_client._open", side_effect=opened):
            # Enumerate declarations, including batch inputs; a new concept tool joins this table.
            for tool, argument in CONCEPT_CODE_ARGUMENTS.items():
                for case, code in enumerate(("", ".", ".."), start=1):
                    requests.clear()
                    with self.subTest(tool=tool, case=case):
                        failed, result = self.call(
                            tool,
                            terminology="other",
                            release="v1",
                            **{argument: [code] if argument == "codes" else code},
                            **({"direction": "child"} if tool == "get_concept_hierarchy" else {}),
                        )
                        self.assertEqual(requests, [])
                        self.assertTrue(failed)
                        self.assertEqual(result["error"]["code"], "invalid_request")
                        self.assertEqual(result["error"]["details"]["parameter"], "code")

    def test_commas_in_hierarchy_and_neighborhood_codes_are_refused_before_upstream(self):
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        cases = (
            ("get_concept_hierarchy", {"direction": "child"}),
            ("get_concept_neighborhood", {"depth": 1, "kinds": ["child"]}),
        )
        for tool, extra in cases:
            with (
                self.subTest(tool=tool),
                patch(
                    "nci_sip_mcp.http_client._open",
                    return_value=FakeResponse(b"{}"),
                ) as opened,
            ):
                failed, result = self.call(
                    tool,
                    terminology="other",
                    release="v1",
                    code="A,B",
                    **extra,
                )
                self.assertEqual(
                    [call.args[0].full_url for call in opened.call_args_list],
                    [],
                    f"{tool} sent a comma-bearing code upstream",
                )
                self.assertTrue(failed, result)
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], "code")

    def test_supported_codes_reach_one_concept_request(self):
        code = "opaque/part?label#value"
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        response = FakeResponse(
            json.dumps(concept(code, terminology="other", version="v1", active=True)).encode()
        )
        with patch("nci_sip_mcp.http_client._open", return_value=response) as opened:
            failed, result = self.call("get_concept", terminology="other", release="v1", code=code)
        self.assertFalse(failed)
        self.assertEqual(result["code"], code)
        self.assertEqual(
            [row.args[0].full_url for row in opened.call_args_list],
            [
                (
                    "https://example.invalid/api/v1/concept/other_v1/"
                    "opaque%2Fpart%3Flabel%23value?include=minimal"
                )
            ],
        )

    def test_relation_failures_keep_returned_values_as_data(self):
        returned_text = "untrusted upstream value"
        original = self.evs.concepts["C3262"]["children"]
        self.evs.concepts["C3262"]["children"] = [{"code": returned_text, "name": "Returned name"}]
        failed, result = self.call(
            "get_concept_neighborhood", code="C3262", depth=2, kinds=["child"]
        )
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "upstream_unavailable")
        requested_codes = [
            code
            for method, _terminology, codes in self.evs.calls
            if method == "get_concepts_by_codes"
            for code in codes
        ]
        self.assertEqual(requested_codes, ["C3262"])
        self.assertNotIn(returned_text, result["error"]["message"])

        self.evs.concepts["C3262"]["children"] = original
        failed, result = self.call(
            "get_concept_neighborhood", code="C3262", depth=2, kinds=["child"]
        )
        self.assertFalse(failed)
        self.assertEqual({row["code"] for row in result["nodes"]}, {"C3262", "C4741"})

    def test_depth_frontier_requires_verifiable_relationship_targets(self):
        returned = "unverified returned value"
        self.evs.concepts["C4741"]["children"] = [{"code": returned}]
        failed, result = self.call(
            "get_concept_neighborhood", code="C3262", kinds=["child"], depth=1
        )
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "upstream_unavailable")
        self.assertNotIn(returned, result["error"]["message"])
        self.evs.concepts["C4741"]["children"] = []
        failed, result = self.call(
            "get_concept_neighborhood", code="C3262", kinds=["child"], depth=1
        )
        self.assertFalse(failed)
        self.assertEqual({row["code"] for row in result["nodes"]}, {"C3262", "C4741"})
        self.assertEqual(result["truncation"], {"occurred": False})

    def test_batch_release_errors_return_every_verified_release_and_mark_partial_omissions(self):
        self.licensed_context("configured-key")
        for case, (versions, served) in enumerate(
            (
                (("26.05d", None), {"served": ["26.05d"], "withheld": ["served"]}),
                (("26.05d", "26.05d"), {"served": ["26.05d"]}),
                (("26.05d", "26.06e"), {"served": ["26.05d", "26.06e"]}),
            ),
            1,
        ):
            rows = [
                concept(code, version=version)
                for code, version in zip(("C3262", "C4741"), versions, strict=True)
            ]
            with (
                self.subTest(case=case),
                patch(
                    "nci_sip_mcp.http_client._open",
                    return_value=FakeResponse(json.dumps(rows).encode()),
                ),
            ):
                failed, result = self.call("get_concepts", codes=["C3262", "C4741"])
                self.assertTrue(failed)
                self.assertEqual(result["error"]["code"], "release_mismatch")
                self.assertEqual(
                    result["error"]["details"],
                    {"requested": "26.06e", "source": "evs"} | served,
                )

    def test_an_absent_release_value_does_not_claim_a_received_value_was_withheld(self):
        self.licensed_context("configured-key")
        row = concept("C3262")
        del row["version"]
        with patch(
            "nci_sip_mcp.http_client._open", return_value=FakeResponse(json.dumps(row).encode())
        ):
            failed, result = self.call("get_concept", code="C3262")
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "release_mismatch")
        self.assertEqual(result["error"]["details"], {"requested": "26.06e", "source": "evs"})
        self.assertIn("resolve_release", result["error"]["message"])

    def test_completion_audit_names_withheld_keys_without_values_or_cross_call_carryover(self):
        self.licensed_context("configured-key")
        # Keep the same server for the audit, but let each pause expire before the next 503.
        clock = Clock()
        self.enterContext(patch("nci_sip_mcp.bounds.monotonic", clock.monotonic))
        for delay, value in ((0, "unchecked-returned-value"), (2, "15"), (15, None)):
            clock.advance(delay)
            with (
                self.subTest(value=value),
                captured() as stream,
                patch("nci_sip_mcp.server.configure_logging"),
                patch("nci_sip_mcp.http_client._open", side_effect=self.retry_failure(value)),
            ):
                failed, result = self.call("get_concept", code="C3262")
            self.assertTrue(failed)
            self.assertEqual(result["error"]["details"]["status"], 503)
            (completion,) = records(stream)
            self.assertEqual(completion["responseCode"], "upstream_unavailable")
            if value == "unchecked-returned-value":
                self.assertEqual(result["error"]["details"]["withheld"], ["retryAfter"])
                self.assertEqual(completion["withheld"], ["retryAfter"])
                self.assertNotIn(value, stream.getvalue())
            else:
                self.assertNotIn("withheld", completion)
                self.assertNotIn("withheld", result["error"]["details"])

    def test_every_published_error_schema_declares_withheld_and_redirect_details(self):
        listing = self.session(lambda client: client.list_tools())
        for tool in listing.tools:
            with self.subTest(tool=tool.name):
                details = tool.output_schema["$defs"]["ErrorRecord"]["properties"]["details"]
                schema = tool.output_schema["$defs"].get("ErrorDetails", details)
                self.assertIn("withheld", schema.get("properties", {}))
                marker = schema["properties"]["withheld"]
                self.assertEqual(marker["type"], "array")
                self.assertEqual(marker["items"].get("type"), "string")
                self.assertEqual(
                    set(marker["items"]["enum"]),
                    {
                        "parameter",
                        "reason",
                        "identifiers",
                        "requested",
                        "source",
                        "found",
                        "served",
                        "surface",
                        "status",
                        "attempts",
                        "retryAfter",
                        "redirectTarget",
                        "seconds",
                        "bound",
                        "limit",
                        "reached",
                        "windowMs",
                        "capability",
                        "cursorRelease",
                        "currentRelease",
                        "missingCodes",
                        "candidates",
                    },
                )
                self.assertNotIn("withheld", schema.get("required", []))
                self.assertEqual(
                    schema["properties"].get("redirectTarget"),
                    {"type": "string", "enum": ["same_origin", "different_origin"]},
                )
                self.assertNotIn("redirectTarget", schema.get("required", []))
                self.assertEqual(schema["properties"].get("windowMs"), {"type": "integer"})
                self.assertNotIn("windowMs", schema.get("required", []))

    def test_http_date_leap_seconds_are_preserved_as_retry_metadata(self):
        for value in (
            "Sat, 31 Dec 2016 23:59:60 GMT",
            "Saturday, 31-Dec-16 23:59:60 GMT",
            "Sat Dec 31 23:59:60 2016",
        ):
            with (
                self.subTest(value=value),
                patch("nci_sip_mcp.http_client._open", side_effect=self.retry_failure(value)),
            ):
                self.licensed_context("configured-key")
                failed, result = self.call("get_concept", code="C3262")
                self.assertTrue(failed)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertEqual(
                    result["error"]["details"],
                    {"surface": "evs", "attempts": 1, "status": 503, "retryAfter": value},
                )


class RetryContractTest(ServerFixture):
    def failed_call(self, tool, arguments, script, *, configured=10):
        self.settings = replace(self.settings, evs_max_attempts=configured)
        self.context = Context(
            self.settings,
            index=self.context.index,
            embedding_provider=self.context.embedding_provider,
        )
        for client in (
            self.context.evs.http,
            self.context.fhir,
            self.context.cadsr.http,
            self.context.cadsr.match_http,
            self.context.ssis.sparql_http,
        ):
            client.sleep = lambda _delay: None
        responses = iter(script)

        def opened(request, _timeout):
            response = next(responses)
            if isinstance(response, int):
                raise HTTPError(
                    request.full_url, response, "Failed", {"Retry-After": "0"}, io.BytesIO(b"{}")
                )
            return response

        with patch("nci_sip_mcp.http_client._open", side_effect=opened) as transport:
            failed, result = self.call(tool, **arguments)
        self.assertTrue(failed, result)
        self.assertEqual(result["error"]["code"], "upstream_unavailable")
        return result["error"]["details"], transport.call_count

    def test_incomplete_response_then_gateway_timeout_exhausts_one_retry(self):
        for tool, arguments, surface in (
            ("list_mapsets", {}, "evs"),
            ("expand_value_set", {"code": "C85492"}, "evs_fhir"),
            ("get_form", {"publicId": "123"}, "cadsr"),
            ("find_data_elements_for_concept", {"conceptCode": "C3262"}, "ssis_sparql"),
        ):
            with self.subTest(tool=tool):
                details, entered = self.failed_call(
                    tool, arguments, [FakeResponse(b"{}", {"Content-Length": "30"}), 504, 403]
                )
                self.assertEqual(entered, 2)
                self.assertEqual(
                    details, {"surface": surface, "attempts": 2, "status": 504, "retryAfter": "0"}
                )

    def test_both_evs_clients_keep_the_one_attempt_opt_out(self):
        for tool, arguments, surface in (
            ("list_mapsets", {}, "evs"),
            ("expand_value_set", {"code": "C85492"}, "evs_fhir"),
        ):
            with self.subTest(tool=tool):
                details, entered = self.failed_call(tool, arguments, [429, 403], configured=1)
                self.assertEqual(entered, 1)
                self.assertEqual(
                    details, {"surface": surface, "attempts": 1, "status": 429, "retryAfter": "0"}
                )

    def test_matching_posts_do_not_replay_a_gateway_failure(self):
        for tool, arguments, status in (
            ("match_data_elements", {"entities": [{"name": "Gender"}]}, 503),
            ("match_value_meanings", {"values": ["Male"]}, 504),
            (
                "harmonize_data_dictionary",
                {"columns": [{"name": "Gender", "sampleValues": ["Male"]}]},
                503,
            ),
        ):
            with self.subTest(tool=tool):
                details, entered = self.failed_call(tool, arguments, [status, 403])
                self.assertEqual(entered, 1)
                self.assertEqual(
                    details,
                    {"surface": "cadsr", "attempts": 1, "status": status, "retryAfter": "0"},
                )
