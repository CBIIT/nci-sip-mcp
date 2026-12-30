import asyncio
import json
import logging
import sys
import unittest
from contextlib import asynccontextmanager, nullcontext
from dataclasses import FrozenInstanceError, replace
from io import StringIO
from itertools import product
from tempfile import TemporaryFile
from time import time
from unittest.mock import patch

from index_cases import activate_sample
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError
from mcp_types import jsonrpc

from fakes import (
    FakeResponse,
    LocalPolicy,
    captured,
    cde_response,
    cde_row,
    code_map,
    concept,
    gdc_map,
    primary_element,
    records,
)
from nci_sip_acceptance.fixture_server import (
    Fixture,
    FixtureServer,
    FixtureSet,
    Response,
    request_key,
)
from nci_sip_mcp import cadsr_content, cadsr_matching, seam, workflows
from nci_sip_mcp.caching import cache_call
from nci_sip_mcp.context import Context
from nci_sip_mcp.errors import PlatformError, correlated
from nci_sip_mcp.http_client import UpstreamTooLargeError
from nci_sip_mcp.permissions import (
    Authority,
    PolicyUnavailableError,
    Principal,
    authority_scope,
    permits,
    require,
    require_operation,
    secured,
)
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.release import RegistryState
from nci_sip_mcp.server import create_mcp
from test_release_selection import initialize_http
from test_server import ServerFixture, pinned, sdk_diagnostics
from test_transport import concept_response, http_app
from test_transport import result as http_result
from test_workflows import WorkflowFixture


def authority(*capabilities, **changes):
    value = Authority(
        Principal("https://issuer.example", "subject", tenant="tenant", client="client"),
        frozenset(capabilities),
        "policy-1",
        time() + 60,
    )
    return replace(value, **changes)


async def modern_response(client, method, **params):
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
    }
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    return await client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )


class AuthorityTest(unittest.TestCase):
    def test_commons_selects_a_code_map_only_for_value_resolution(self):
        arguments = {"commons": "PDC"}
        with authority_scope(authority("get_concept", "resolve_stored_value")):
            require_operation("get_concept", arguments)
            with self.assertRaises(PlatformError) as raised:
                require_operation("resolve_stored_value", arguments)
        self.assertEqual(raised.exception.code, "permission_denied")

    def test_sample_columns_select_value_matching_only_for_dictionary_harmonization(self):
        arguments = {"columns": [{"sampleValues": ["yes"]}]}
        with authority_scope(
            authority("get_concept", "harmonize_data_dictionary", "match_data_elements")
        ):
            require_operation("get_concept", arguments)
            with self.assertRaises(PlatformError) as raised:
                require_operation("harmonize_data_dictionary", arguments)
        self.assertEqual(raised.exception.code, "permission_denied")

    def test_scope_marks_the_request_secured_only_while_it_lasts(self):
        self.assertTrue(permits("get_concept"))
        for scoped in (None, authority("get_concept")):
            with self.subTest(authority=scoped), authority_scope(scoped):
                self.assertTrue(secured())
            self.assertFalse(secured())

    def test_a_secured_request_permits_only_granted_tools_the_server_has(self):
        with authority_scope(authority("get_concept", "no_such_tool")):
            self.assertIs(permits("get_concept"), True)
            self.assertIs(permits("lookup"), False)
            self.assertIs(permits("no_such_tool"), False)
        with authority_scope(None):
            self.assertIs(permits("get_concept"), False)

    def test_snapshot_cannot_gain_permissions_from_a_mutated_input_set(self):
        capabilities = {"get_concept"}
        snapshot = authority(capabilities=capabilities)
        capabilities.add("get_data_element")
        with authority_scope(snapshot), self.assertRaises(PlatformError) as raised:
            require("get_data_element")
        self.assertEqual(raised.exception.code, "permission_denied")

    def test_unbounded_expiry_does_not_grant_access(self):
        with (
            authority_scope(authority("get_concept", expires_at=float("inf"))),
            self.assertRaises(PlatformError) as raised,
        ):
            require("get_concept")
        self.assertEqual(raised.exception.code, "permission_denied")

    def test_unknown_capability_cannot_grant_an_operation(self):
        with authority_scope(authority("invented")), self.assertRaises(PlatformError) as raised:
            require("invented")
        self.assertEqual(raised.exception.code, "permission_denied")

    def test_a_held_snapshot_identity_cannot_be_reassigned(self):
        with self.assertRaises(FrozenInstanceError):
            authority().principal.subject = "other"

    def test_missing_expired_and_unversioned_policy_denies(self):
        policies = [
            None,
            authority("get_concept", expires_at=0),
            authority("get_concept", policy_version=""),
        ]
        for policy in policies:
            with self.subTest(policy=policy), authority_scope(policy):
                with self.assertRaises(PlatformError) as raised:
                    require("get_concept")
                self.assertEqual(raised.exception.code, "permission_denied")
                self.assertEqual(raised.exception.details, {})

    def test_scope_restores_outer_authority_even_after_failure(self):
        with authority_scope(authority("get_concept")):
            with self.assertRaises(PlatformError), authority_scope(None):
                require("get_concept")
            require("get_concept")
            with self.assertRaises(PlatformError) as raised:
                require("get_data_element")
        self.assertEqual(raised.exception.code, "permission_denied")
        require("get_data_element")  # Trusted-local scope is restored.


class ResourceGrantTest(ServerFixture):
    def test_each_metadata_resource_obeys_its_grant_and_policy_revocation(self):
        """Given a resource grant, its MCP read succeeds until the resolver revokes it."""
        invoke(self.context, "index_codes", ["C3262"])
        cases = (
            ("resolve_release", "ncit://release/26.06e", ("version",), "26.06e"),
            (
                "search_concepts",
                "ncit://index/manifest/26.06e",
                ("version",),
                "26.06e",
            ),
            (
                "resolve_registry_release",
                "cadsr://registry/release",
                ("generatedAt",),
                "2026-07-01T22:19",
            ),
            (
                "get_code_map",
                "cadsr://crosswalk/crdc",
                ("codeMaps", 0, "dataElement", "publicId"),
                "123",
            ),
        )
        with (
            patch("nci_sip_mcp.permissions.time", return_value=1000),
            patch.object(
                self.context.cadsr,
                "resolve_registry_release",
                return_value=RegistryState("2026-07-01T22:19", "distribution"),
            ),
            patch.object(self.context.cadsr, "get_crdc_list", return_value=[code_map()]),
        ):
            for capability, uri, path, expected in cases:
                with self.subTest(uri=uri):
                    observed = asyncio.run(self.read_then_revoke(capability, uri, path))
                    self.assertEqual(observed, (expected, (0, "private"), "permission_denied"))

    async def read_then_revoke(self, capability, uri, path):
        current = authority(capability, expires_at=1060)

        async def resolve():
            return current

        server = create_mcp(self.settings, context=self.context, authority_resolver=resolve)
        async with Client(server, cache=None) as client:
            allowed = await client.read_resource(uri)
            value = json.loads(allowed.contents[0].text)
            for key in path:
                value = value[key]
            current = authority(expires_at=1060)
            with self.assertRaises(MCPError) as denied:
                await client.read_resource(uri)
            return (
                value,
                (allowed.ttl_ms, allowed.cache_scope),
                denied.exception.data["error"]["code"],
            )


class RegistryPermissionTest(ServerFixture):
    def test_incomplete_principal_cannot_retrieve_content_from_shared_registry(self):
        for field in ("issuer", "subject"):
            self.evs.calls.clear()
            snapshot = authority("get_concept")
            snapshot = replace(snapshot, principal=replace(snapshot.principal, **{field: ""}))
            with self.subTest(field=field), authority_scope(snapshot):
                result = invoke(self.context, "get_concept", **pinned(code="C3262"))
                self.assertEqual(set(result), {"error"})
                self.assertEqual(result["error"]["code"], "permission_denied")
                self.assertEqual(self.evs.calls, [])

    def test_shared_producers_cannot_select_public_hints_under_caller_authority(self):
        with authority_scope(authority("get_concept")), cache_call() as hint:
            result = invoke(self.context, "get_concept", **pinned(code="C3262"))
        self.assertEqual(result["code"], "C3262")
        self.assertEqual(hint, {"ttlMs": 0, "cacheScope": "private"})

    def test_denied_call_has_no_content_or_upstream_requests(self):
        before = list(self.evs.calls)
        with authority_scope(authority("get_data_element")):
            result = invoke(
                self.context, "get_concept", **pinned(code="C3262"), _correlation_id="denied"
            )
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(result["error"]["correlationId"], "denied")
        self.assertNotIn("C3262", str(result))
        self.assertEqual(self.evs.calls, before)

    def test_allowed_call_returns_retrieved_content(self):
        with authority_scope(authority("get_concept")):
            result = invoke(self.context, "get_concept", **pinned(code="C3262"))
        self.assertEqual(result["code"], "C3262")
        self.assertEqual(result["name"], "Neoplasm")


class SurfacePermissionTest(ServerFixture):
    def test_prompt_with_a_nameless_dependency_is_denied_before_prompt_lookup(self):
        prompt = {
            "title": "Fixture",
            "adds": "Fixture",
            "arguments": [],
            "tools": ["get_concept"],
            "template": "Concept prompt",
        }
        catalogue = {
            "valid_dependency": prompt,
            "invalid_dependency": {**prompt, "tools": [None]},
        }

        async def inspect(client):
            with self.assertRaises(MCPError) as raised:
                await client.get_prompt("invalid_dependency")
            self.assertEqual(
                (raised.exception.data or {}).get("error", {}).get("code"), "permission_denied"
            )
            allowed = await client.get_prompt("valid_dependency")
            self.assertEqual(allowed.messages[0].content.text, "Concept prompt")

        with patch("nci_sip_mcp.registry._templates", return_value=catalogue):
            self.secured_session(["get_concept"], inspect)

    def test_an_unknown_prompt_under_a_caller_policy_is_denied_not_reported_unknown(self):
        async def inspect(client):
            with self.assertRaises(MCPError) as raised:
                await client.get_prompt("no_such_prompt")
            self.assertEqual(raised.exception.code, -32010)
            self.assertEqual(
                (raised.exception.data or {}).get("error", {}).get("code"), "permission_denied"
            )

        self.secured_session(["get_concept"], inspect)

    def test_a_refused_prompt_and_resource_share_a_number_the_sdk_does_not_use(self):
        # The number means "refused" only while the SDK gives it no meaning of its own.
        self.assertNotIn(-32010, vars(jsonrpc).values())
        self.assertIn(-32001, vars(jsonrpc).values())

        async def inspect(client):
            refusals = []
            for request in (
                client.get_prompt("protocol_authoring", {"concepts": "C1"}),
                client.read_resource("cadsr://data-element/2200604"),
            ):
                with self.assertRaises(MCPError) as raised:
                    await request
                refusals.append((raised.exception.code, raised.exception.data["error"]["code"]))
            self.assertEqual(refusals, [(-32010, "permission_denied")] * 2)

        self.secured_session(["get_concept"], inspect)

    def test_denied_tool_shares_its_generated_correlation_with_the_completion_record(self):
        async def inspect(client):
            return await client.call_tool("get_concept", {"code": "C3262"})

        with captured() as stream:
            denied = self.secured_session(["get_data_element"], inspect)
        (record,) = records(stream)
        self.assertTrue(denied.is_error)
        self.assertEqual(denied.structured_content["error"]["code"], "permission_denied")
        self.assertEqual(
            denied.structured_content["error"]["correlationId"], record["correlationId"]
        )
        self.assertTrue(record["correlationId"])
        self.assertEqual(self.evs.calls, [])

    def test_expired_policy_refuses_catalogue_instead_of_looking_like_empty_access(self):
        current = authority()

        async def resolve():
            return current

        async def scenario():
            nonlocal current
            server = create_mcp(self.settings, context=self.context, authority_resolver=resolve)
            async with Client(server, cache=None) as client:
                self.assertEqual((await client.list_tools()).tools, [])
                current = replace(current, expires_at=0)
                with self.assertRaises(MCPError) as refused:
                    await client.list_tools()
                self.assertEqual(refused.exception.data["error"]["code"], "permission_denied")

        asyncio.run(scenario())
        self.assertEqual(self.evs.calls, [])

    def test_secured_stdio_cannot_reassign_a_sessions_principal(self):
        current = authority("get_concept")

        async def resolve():
            return current

        async def scenario():
            nonlocal current
            server = create_mcp(self.settings, context=self.context, authority_resolver=resolve)
            async with Client(server) as client:
                first = await client.call_tool(
                    "get_concept", {"terminology": "ncit", "code": "C3262"}
                )
                self.assertFalse(first.is_error)
                current = replace(current, principal=replace(current.principal, tenant="other"))
                second = await client.call_tool(
                    "get_concept", {"terminology": "ncit", "code": "C3262"}
                )
                self.assertEqual(second.structured_content["error"]["code"], "permission_denied")

        asyncio.run(scenario())

    def test_profile_remains_an_upper_bound_even_when_policy_grants_other_groups(self):
        self.settings = replace(self.settings, profile="evs")

        async def inspect(client):
            self.assertEqual((await client.list_tools()).tools, [])
            denied = await client.call_tool("get_data_element", {"publicId": "2200604"})
            self.assertEqual(denied.structured_content["error"]["code"], "permission_denied")

        self.secured_session(["get_data_element"], inspect)

    def test_allowed_resource_returns_content_and_allowed_prompt_renders(self):
        async def inspect(client):
            prompts = await client.list_prompts()
            self.assertEqual([row.name for row in prompts.prompts], ["protocol_authoring"])
            prompt = await client.get_prompt("protocol_authoring", {"concepts": "C3262"})
            self.assertIn("C3262", str(prompt.messages))
            resource = await client.read_resource("ncit://concept/26.06e/C3262")
            self.assertIn('"code": "C3262"', resource.contents[0].text)
            self.assertEqual((resource.ttl_ms, resource.cache_scope), (0, "private"))

        self.secured_session(
            [
                "get_concept",
                "resolve_release",
                "find_data_elements_for_concept",
                "get_data_element",
                "get_form",
            ],
            inspect,
        )

    def secured_session(self, capabilities, interaction):
        async def resolve():
            return authority(*capabilities)

        async def run():
            server = create_mcp(self.settings, context=self.context, authority_resolver=resolve)
            async with Client(server) as client:
                return await interaction(client)

        return asyncio.run(run())

    def test_all_permissible_value_lookup_grants_allow_primary_concept(self):
        async def lookup(client):
            return await client.call_tool(
                "get_concept_for_permissible_value",
                {"dataElementId": "123", "value": "Male", "release": "26.06e"},
            )

        raw = primary_element(
            publicId="123",
            value="Male",
            codes=[
                {
                    "conceptCode": "C3262",
                    "evsSource": "NCI_CONCEPT_CODE",
                    "primaryIndicator": "Yes",
                }
            ],
        )
        with patch.object(self.context.cadsr, "get_data_element", return_value=raw):
            response = self.secured_session(
                ["get_concept_for_permissible_value", "get_data_element", "get_concept"], lookup
            )
        self.assertFalse(response.is_error, response.content)
        self.assertEqual(response.structured_content["code"], "C3262")

    def test_catalogues_are_filtered_and_private(self):
        async def inspect(client):
            tools = await client.list_tools()
            prompts = await client.list_prompts()
            resources = await client.list_resources()
            templates = await client.list_resource_templates()
            self.assertEqual([tool.name for tool in tools.tools], ["get_concept"])
            self.assertEqual(prompts.prompts, [])
            self.assertEqual(resources.resources, [])
            self.assertEqual(
                [str(row.uri_template) for row in templates.resource_templates],
                ["ncit://concept/{release}/{code}"],
            )
            for result in (tools, prompts, resources, templates):
                self.assertEqual(result.cache_scope, "private")
                self.assertEqual(result.ttl_ms, 0)

        self.secured_session(["get_concept"], inspect)

    def test_a_tool_is_listed_only_with_every_permission_it_always_needs(self):
        def listed(*grants):
            async def names(client):
                return {tool.name for tool in (await client.list_tools()).tools}

            return self.secured_session(list(grants), names)

        for tool, needed in (
            ("ground_value", ["get_concept", "find_data_elements_for_concept"]),
            ("expand_cohort", ["get_concept_hierarchy", "get_concept_neighborhood"]),
            ("harmonize_data_dictionary", ["match_data_elements"]),
            ("get_concept_for_permissible_value", ["get_data_element", "get_concept"]),
        ):
            with self.subTest(tool):
                self.assertEqual(listed(tool, *needed), {tool, *needed})
                for missing in needed:
                    held = [name for name in needed if name != missing]
                    self.assertEqual(listed(tool, *held), set(held))

    def test_policy_is_resolved_again_for_calls_and_catalogues(self):
        current = authority("get_concept")
        # ServerFixture silences logging; this test reads the diagnostic.
        disabled = logging.root.manager.disable
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, disabled)

        async def resolve():
            if isinstance(current, Exception):
                raise current
            return current

        async def run():
            nonlocal current
            async with Client(
                create_mcp(self.settings, context=self.context, authority_resolver=resolve)
            ) as client:
                first = await client.call_tool("get_concept", pinned(code="C3262"))
                self.assertFalse(first.is_error)
                current = authority("get_data_element", policy_version="policy-2")
                denied = await client.call_tool("get_concept", pinned(code="C3262"))
                self.assertEqual(denied.structured_content["error"]["code"], "permission_denied")
                self.assertEqual(
                    [t.name for t in (await client.list_tools()).tools], ["get_data_element"]
                )
                current = PolicyUnavailableError("private policy backend information")
                with self.assertLogs("nci_sip_mcp.server_permissions", level="WARNING") as logs:
                    failed = await client.call_tool("get_concept", pinned(code="C3262"))
                self.assertEqual(failed.structured_content["error"]["code"], "permission_denied")
                self.assertNotIn("backend", str(failed))
                record = json.loads(logs.records[0].getMessage())
                self.assertEqual(record["event"], "policy_unavailable")
                self.assertEqual(record["errorType"], "PolicyUnavailableError")
                self.assertNotIn("backend", logs.records[0].getMessage())
                current = authority("get_concept", policy_version="policy-3")
                self.assertFalse(
                    (await client.call_tool("get_concept", pinned(code="C3262"))).is_error
                )

        asyncio.run(run())

    def test_an_unexpected_policy_failure_or_unusable_expiry_denies_without_its_text(self):
        disabled = logging.root.manager.disable
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, disabled)

        def fail():
            raise KeyError("private policy backend information")

        async def run(mode, failure):
            broken = False

            async def resolve():
                return failure() if broken else authority("get_concept")

            server = create_mcp(self.settings, context=self.context, authority_resolver=resolve)
            async with Client(server, mode=mode) as client:
                broken = True
                failed = await client.call_tool("get_concept", pinned(code="C3262"))
                self.assertEqual(failed.structured_content["error"]["code"], "permission_denied")
                self.assertNotIn("backend", str(failed))
                with self.assertRaises(MCPError) as listed:
                    await client.list_tools()
                self.assertNotIn("backend", str(listed.exception))

        failures = (
            (fail, "KeyError"),
            (lambda: authority("get_concept", expires_at=None), "TypeError"),
            (lambda: authority("get_concept", expires_at="2027-01-01T00:00:00Z"), "TypeError"),
        )
        for mode, (failure, logged) in product(("auto", "legacy"), failures):
            with (
                self.subTest(mode=mode, logged=logged),
                self.assertLogs("nci_sip_mcp.server_permissions", level="WARNING") as logs,
            ):
                asyncio.run(run(mode, failure))
            for entry in logs.records:
                self.assertEqual(json.loads(entry.getMessage())["errorType"], logged)
                self.assertNotIn("backend", entry.getMessage())
        self.assertEqual(self.evs.calls, [])

    def test_guessed_tools_are_generic_denials_before_any_request(self):
        async def inspect(client):
            for name in ("get_concept", "invented"):
                result = await client.call_tool(name, {"code": "C3262"})
                self.assertTrue(result.is_error)
                self.assertEqual(result.structured_content["error"]["code"], "permission_denied")
                self.assertEqual(
                    result.content[0].text,
                    json.dumps(result.structured_content, separators=(",", ":"), sort_keys=True),
                )
                self.assertNotIn(name, str(result.structured_content))
                self.assertEqual(result.meta["cacheScope"], "private")
            self.assertEqual(self.evs.calls, [])

        self.secured_session(["get_data_element"], inspect)

    def test_guessed_resource_and_prompt_are_denied(self):
        async def inspect(client):
            with self.assertRaises(MCPError) as resource:
                await client.read_resource(
                    "ncit://concept/26.06e/C3262", meta={"correlationId": "resource-refused"}
                )
            self.assertEqual(resource.exception.data["error"]["code"], "permission_denied")
            self.assertEqual(resource.exception.data["error"]["correlationId"], "resource-refused")
            with self.assertRaises(MCPError) as prompt:
                await client.get_prompt(
                    "protocol_authoring",
                    {"concepts": "C3262"},
                    meta={"correlationId": "prompt-refused"},
                )
            self.assertEqual(prompt.exception.data["error"]["code"], "permission_denied")
            self.assertEqual(prompt.exception.data["error"]["correlationId"], "prompt-refused")
            self.assertEqual(self.evs.calls, [])

        self.secured_session(["get_data_element"], inspect)

    def test_a_uri_too_long_for_a_resource_is_denied_like_any_other_without_a_grant(self):
        async def inspect(client):
            refusals = []
            for code in ("C3262", "C" + "1" * 3000):
                with captured() as stream, self.assertRaises(MCPError) as denied:
                    await client.read_resource(
                        f"ncit://concept/26.06e/{code}", meta={"correlationId": "uri-denied"}
                    )
                refusals.append((denied.exception.code, denied.exception.data, records(stream)))
            self.assertEqual(refusals[0][1]["error"]["code"], "permission_denied")
            self.assertEqual(refusals[0][1]["error"]["correlationId"], "uri-denied")
            self.assertEqual(refusals[1], refusals[0])

        self.secured_session(["get_data_element"], inspect)

    def test_a_uri_too_long_for_a_permitted_resource_is_one_correlated_audited_refusal(self):
        async def inspect(client):
            uri = "ncit://concept/26.06e/C" + "1" * 3000
            with captured() as stream, self.assertRaises(MCPError) as refused:
                await client.read_resource(uri, meta={"correlationId": "uri-refused"})
            error = json.loads(str(refused.exception))["error"]
            self.assertEqual(
                (error["code"], error["details"]["parameter"], error["correlationId"]),
                ("invalid_request", "uri", "uri-refused"),
            )
            (completion,) = records(stream)
            self.assertEqual(
                (completion["tool"], completion["responseCode"], completion["correlationId"]),
                ("concept_resource", "invalid_request", "uri-refused"),
            )
            self.assertNotIn("1" * 300, stream.getvalue())
            self.assertEqual(self.evs.calls, [])

        self.secured_session(["get_concept"], inspect)

    def test_explicit_release_content_is_still_private(self):
        async def inspect(client):
            result = await client.call_tool("get_concept", pinned(code="C3262"))
            self.assertFalse(result.is_error)
            self.assertEqual(result.structured_content["code"], "C3262")
            self.assertEqual(result.meta["ttlMs"], 0)
            self.assertEqual(result.meta["cacheScope"], "private")

        self.secured_session(["get_concept"], inspect)

    def test_a_protected_resource_read_audits_identifiers_like_a_protected_tool_call(self):
        async def inspect(client):
            with captured() as tool_stream:
                called = await client.call_tool("get_concept", pinned(code="C3262"))
            with captured() as read_stream:
                await client.read_resource("ncit://concept/26.06e/C3262")
            return called, records(tool_stream), records(read_stream), read_stream.getvalue()

        called, (tool,), (read,), read_text = self.secured_session(["get_concept"], inspect)
        self.assertFalse(called.is_error)
        self.assertEqual((read["tool"], read["responseCode"]), ("concept_resource", "ok"))

        def protected(record):
            return {name: json.dumps(value) for name, value in record["parameters"].items()}

        # Release and code take the same hashed name and value on both paths.
        self.assertEqual(len(protected(read)), 2)
        self.assertLessEqual(protected(read).items(), protected(tool).items())
        self.assertNotIn("C3262", read_text)


class CompoundPermissionTest(WorkflowFixture):
    def test_expiry_during_cohort_roles_blocks_hierarchy_read(self):
        now = time()
        read = self.evs.get_concepts_by_codes
        selections = []

        def concepts(*args, **kwargs):
            nonlocal now
            selections.append(kwargs.get("include"))
            rows = read(*args, **kwargs)
            now += 120
            return rows

        with (
            authority_scope(
                authority("expand_cohort", "get_concept_neighborhood", "get_concept_hierarchy")
            ),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(self.evs, "get_concepts_by_codes", side_effect=concepts),
        ):
            result = self.call("expand_cohort", conceptCode="C1")
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(selections, ["minimal,roles"])

    def test_expiry_during_search_blocks_grounding_concept_read(self):
        now = time()

        def search(*args, **kwargs):
            nonlocal now
            now += 120
            return 1, [concept("C1", active=True)]

        with (
            authority_scope(
                authority(
                    "ground_value",
                    "search_concepts",
                    "get_concept",
                    "find_data_elements_for_concept",
                )
            ),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(self.evs, "search_concepts", create=True, side_effect=search),
        ):
            result = self.call(text="Neoplasm")
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertNotIn(("get_concept", "ncit_26.06e", "C1"), self.evs.calls)
        self.assertEqual(self.ssis.calls, [])

    def test_expiry_during_cohort_release_discovery_blocks_neighborhood_reads(self):
        now = time()
        read = self.evs.get_terminologies
        release_reads = []

        def releases(*args, **kwargs):
            nonlocal now
            rows = read(*args, **kwargs)
            release_reads[:] = self.evs.calls
            now += 120
            return rows

        with (
            authority_scope(
                authority("expand_cohort", "get_concept_neighborhood", "get_concept_hierarchy")
            ),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(self.evs, "get_terminologies", side_effect=releases),
        ):
            result = self.call("expand_cohort", conceptCode="C1")
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(self.evs.calls, release_reads)

    def test_expiry_after_value_resolution_blocks_the_concept_child(self):
        def assert_expired(source):
            now = time()

            def values(*args, **kwargs):
                nonlocal now
                now += 120
                return primary_element(
                    publicId="123",
                    value="Male",
                    codes=[{"conceptCode": "C1", "primaryIndicator": "Yes", **source}],
                )

            with (
                authority_scope(
                    authority(
                        "get_concept_for_permissible_value", "get_data_element", "get_concept"
                    )
                ),
                patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
                patch.object(self.context.cadsr, "get_data_element", side_effect=values),
            ):
                result = self.call(
                    "get_concept_for_permissible_value", dataElementId="123", value="Male"
                )
            self.assertEqual(set(result), {"error"})
            self.assertEqual(result["error"]["code"], "permission_denied")
            self.assertNotIn(("get_concept", "ncit_26.06e", "C1"), self.evs.calls)

        for source in ({}, {"evsSource": "NCI_CONCEPT_CODE"}):
            with self.subTest(source=source):
                assert_expired(source)

    def test_expiry_during_release_discovery_blocks_text_search(self):
        now = time()
        read = self.evs.get_terminologies

        def releases(*args, **kwargs):
            nonlocal now
            rows = read(*args, **kwargs)
            now += 120
            return rows

        with (
            authority_scope(
                authority(
                    "ground_value",
                    "search_concepts",
                    "get_concept",
                    "find_data_elements_for_concept",
                )
            ),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(self.evs, "get_terminologies", side_effect=releases),
            patch.object(
                self.evs, "search_concepts", create=True, return_value=(0, [])
            ) as searches,
        ):
            result = self.call(text="Neoplasm")
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(searches.call_count, 0)

    def test_expiry_during_release_discovery_blocks_permissible_value_read(self):
        now = 1000
        read = self.evs.get_terminologies

        def releases(*args, **kwargs):
            nonlocal now
            rows = read(*args, **kwargs)
            now += 120
            return rows

        with (
            authority_scope(
                authority(
                    "get_concept_for_permissible_value",
                    "get_data_element",
                    "get_concept",
                    expires_at=1060,
                )
            ),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(self.evs, "get_terminologies", side_effect=releases),
            patch(
                "nci_sip_mcp.http_client._open",
                return_value=FakeResponse(json.dumps(primary_element()).encode()),
            ) as requests,
        ):
            result = self.call(
                "get_concept_for_permissible_value",
                dataElementId="2178439",
                value="To a large extent",
            )
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertTrue(self.evs.calls)
        self.assertEqual(requests.call_args_list, [])

    def test_denied_dictionary_child_precedes_matching(self):
        with (
            authority_scope(authority("harmonize_data_dictionary")),
            patch.object(self.context.cadsr, "match_data_element") as reads,
        ):
            result = self.call("harmonize_data_dictionary", columns=[{"name": "Q"}])
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(reads.call_count, 0)

    def test_denied_value_concept_child_precedes_graph_and_release_reads(self):
        for child in ("get_concept", "get_data_element"):
            with (
                self.subTest(child=child),
                authority_scope(authority("get_concept_for_permissible_value", child)),
                patch.object(
                    self.context.cadsr,
                    "get_data_element",
                    side_effect=AssertionError("Denied read"),
                ),
            ):
                result = self.call(
                    "get_concept_for_permissible_value", dataElementId="123", value="II"
                )
                self.assertEqual(set(result), {"error"})
                self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(self.evs.calls, [])
        self.assertEqual(self.ssis.calls, [])

    def test_child_permissions_cannot_grant_the_direct_workflow_parent(self):
        with (
            authority_scope(authority("get_concept", "find_data_elements_for_concept")),
            cache_call(),
            correlated(),
            self.assertRaises(PlatformError) as refused,
        ):
            workflows.ground_value(self.context, conceptCode="C1")
        self.assertEqual(refused.exception.code, "permission_denied")
        self.assertEqual(self.evs.calls, [])
        self.assertEqual(self.ssis.calls, [])

    def test_expiry_between_dictionary_columns_stops_matching_without_partial_content(self):
        now = time()
        requested = []

        def match(entity, headers):
            nonlocal now
            requested.append(entity["entity"])
            now += 120
            return cde_response(entity["entity"], [cde_row()])["matchResults"]

        with (
            authority_scope(authority("harmonize_data_dictionary", "match_data_elements")),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(self.context.cadsr, "match_data_element", side_effect=match),
        ):
            result = self.call(
                "harmonize_data_dictionary", columns=[{"name": "Q"}, {"name": "Later"}]
            )
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(requested, ["Q"])

    def test_expiry_between_mapset_and_exact_maps_stops_grounding_without_partial_content(self):
        now = time()
        requested = []

        def mapset(selected):
            nonlocal now
            requested.append("mapset")
            now += 120
            return {"code": "NCIt_Maps_To_GDC", "version": "26.06e"}

        with (
            authority_scope(
                authority(
                    "ground_value",
                    "get_concept",
                    "find_data_elements_for_concept",
                    "resolve_stored_value",
                )
            ),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(
                self.evs,
                "get_gdc_mapset",
                create=True,
                side_effect=mapset,
            ),
            patch.object(self.evs, "get_gdc_maps", create=True, return_value=[gdc_map()]) as maps,
        ):
            result = self.call(conceptCode="C1", commons="GDC")
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(requested, ["mapset"])
        self.assertEqual(maps.call_count, 0)

    def test_reused_producers_deny_before_direct_client_access(self):
        actions = [
            lambda: cadsr_matching.match_entities(self.context, [{"entity": "stage"}], {}, 10),
            lambda: cadsr_matching.match_values(self.context, ["II"], {}),
            lambda: cadsr_content.read_code_maps(self.context),
            lambda: seam.get_concept_for_permissible_value(
                self.context, dataElementId="123", value="II"
            ),
            lambda: seam.resolve_stored_value(self.context, "C1", "CRDC"),
        ]
        for action in actions:
            with (
                self.subTest(action=action),
                authority_scope(authority()),
                correlated(),
                cache_call(),
            ):
                with self.assertRaises(PlatformError) as raised:
                    action()
                self.assertEqual(raised.exception.code, "permission_denied")
                self.assertEqual(self.evs.calls, [])
                self.assertEqual(self.ssis.calls, [])

    def test_match_entities_requires_permission_even_with_no_entities(self):
        context = Context(replace(self.settings, cadsr_base_url="https://cadsr.example"))
        with (
            correlated("empty-match"),
            patch("nci_sip_mcp.permissions.time", return_value=0),
            patch("nci_sip_mcp.models.utc_now_iso", return_value="2026-10-01T00:00:00Z"),
            patch.object(context.cadsr, "match_data_element") as upstream,
        ):
            with (
                authority_scope(authority(expires_at=60)),
                self.assertRaises(PlatformError) as refused,
            ):
                cadsr_matching.match_entities(context, [], {}, 10)
            self.assertEqual(refused.exception.code, "permission_denied")
            with authority_scope(authority("match_data_elements", expires_at=60)):
                groups, provenance = cadsr_matching.match_entities(context, [], {}, 10)
            self.assertEqual(groups, [])
            self.assertEqual(
                provenance,
                {
                    "release": {"registry": "cadsr"},
                    "source": "cadsr_rest",
                    "servedBy": "live",
                    "retrievedAt": "2026-10-01T00:00:00Z",
                    "correlationId": "empty-match",
                    "sourceUri": "https://cadsr.example/NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch",
                },
            )
            upstream.assert_not_called()

    def test_direct_workflow_cannot_bypass_dependency_checks(self):
        with authority_scope(authority("ground_value")), self.assertRaises(PlatformError) as raised:
            workflows.ground_value(self.context, conceptCode="C1")
        self.assertEqual(raised.exception.code, "permission_denied")
        self.assertEqual(self.evs.calls, [])
        self.assertEqual(self.ssis.calls, [])

    def test_expiry_between_concept_and_graph_reads_refuses_new_child(self):
        now = time()
        read = self.evs.get_concept

        def expire(*args, **kwargs):
            nonlocal now
            result = read(*args, **kwargs)
            now += 120
            return result

        with (
            authority_scope(
                authority("ground_value", "get_concept", "find_data_elements_for_concept")
            ),
            patch("nci_sip_mcp.permissions.time", side_effect=lambda: now),
            patch.object(self.evs, "get_concept", side_effect=expire),
        ):
            result = self.call(conceptCode="C1")
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(self.ssis.calls, [])

    def test_grounding_preflights_each_child_before_any_read(self):
        capabilities = {
            "ground_value",
            "get_concept",
            "find_data_elements_for_concept",
            "search_concepts",
            "resolve_stored_value",
            "get_code_map",
        }
        for missing in capabilities - {"ground_value"}:
            with (
                self.subTest(missing=missing),
                authority_scope(authority(*(capabilities - {missing}))),
            ):
                result = self.call(text="Neoplasm", commons="CRDC")
                self.assertEqual(result["error"]["code"], "permission_denied")
                self.assertEqual(self.evs.calls, [])
                self.assertEqual(self.ssis.calls, [])

    def test_code_grounding_needs_no_text_or_stored_value_permissions(self):
        with authority_scope(
            authority("ground_value", "get_concept", "find_data_elements_for_concept")
        ):
            result = self.call(conceptCode="C1", release="26.06e")
        self.assertEqual(result["concept"]["code"], "C1")
        self.assertNotIn("storedValues", result)

    def test_cohort_preflights_both_graph_permissions(self):
        for permitted in ("get_concept_hierarchy", "get_concept_neighborhood"):
            with (
                self.subTest(permitted=permitted),
                authority_scope(authority("expand_cohort", permitted)),
            ):
                result = self.call("expand_cohort", conceptCode="C1")
                self.assertEqual(result["error"]["code"], "permission_denied")
                self.assertEqual(self.evs.calls, [])

    def test_dictionary_samples_require_value_permission_before_matching(self):
        with authority_scope(authority("harmonize_data_dictionary", "match_data_elements")):
            result = self.call(
                "harmonize_data_dictionary", columns=[{"name": "stage", "sampleValues": ["II"]}]
            )
        self.assertEqual(result["error"]["code"], "permission_denied")


@asynccontextmanager
async def signed_in_app(settings, context, resolve):
    """One verified token; `resolve` decides alone what its caller may do."""
    policy = LocalPolicy()
    async with http_app(
        settings,
        context,
        auth=policy.bundle.auth,
        token_verifier=policy,
        authority_resolver=resolve,
    ) as client:
        client.headers["Authorization"] = f"Bearer {policy.token.token}"
        yield client


class ProtectedResourceCorrelationTest(ServerFixture):
    @patch("nci_sip_mcp.server.configure_logging")
    def test_authorized_http_resource_correlation_reaches_upstream_wire_and_audit(self, _):
        supplied = "authorized-resource-42"
        reply = Response(body=concept("C3262", "Neoplasm", active=True))
        with captured() as stream:
            envelope, upstream_id = self._read_authorized_concept(reply, supplied)

        self.assertIn("result", envelope)
        content = json.loads(envelope["result"]["contents"][0]["text"])
        (completion,) = records(stream)
        self.assertEqual(content["code"], "C3262")
        self.assertEqual(
            (completion["tool"], completion["responseCode"], completion["outboundRequests"]),
            ("concept_resource", "ok", 1),
        )
        self.assertEqual(
            (upstream_id, content["provenance"]["correlationId"], completion["correlationId"]),
            (supplied, supplied, supplied),
        )

    @patch("nci_sip_mcp.server.configure_logging")
    def test_protected_resource_not_found_keeps_correlation_out_of_sdk_diagnostic(self, _):
        marker = "resource-license-correlation-canary"
        for transport, read in (("http", self._http_not_found), ("stdio", self._stdio_not_found)):
            with self.subTest(transport=transport):
                error, upstream_id, completions, diagnostics = read(marker)
                self._assert_not_found_correlation(
                    error, upstream_id, completions, diagnostics, marker
                )

    def _http_not_found(self, marker):
        settings = replace(self.settings, evs_license_key=marker, http_sessions="stateless")
        with captured() as stream, sdk_diagnostics() as diagnostics:
            envelope, upstream_id = self._read_authorized_concept(
                Response(status=404), marker, settings=settings
            )

        self.assertIn("error", envelope)
        self.assertEqual(len(records(diagnostics, "diagnostic")), 1)
        error = json.loads(envelope["error"]["message"])["error"]
        return error, upstream_id, stream, diagnostics

    def _stdio_not_found(self, marker):
        script = """
from time import time
from nci_sip_mcp.config import Settings
from nci_sip_mcp.permissions import Authority, Principal
from nci_sip_mcp.server import create_mcp

async def resolve():
    return Authority(Principal("https://issuer.example", "subject"),
                     frozenset({"get_concept"}), "policy", time() + 60)

create_mcp(Settings.from_env(), authority_resolver=resolve).run()
"""

        async def read(upstream, log):
            params = StdioServerParameters(
                command=sys.executable,
                args=["-c", script],
                env={
                    "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
                    "NCI_SIP_EVS_BASE_URL": upstream.base_url("evs"),
                    "NCI_SIP_EVS_LICENSE_KEY": marker,
                    "NCI_SIP_LOG_LEVEL": "INFO",
                },
            )
            async with Client(stdio_client(params, errlog=log)) as client:
                with self.assertRaises(MCPError) as raised:
                    await client.read_resource(
                        "ncit://concept/26.06e/C3262", meta={"correlationId": marker}
                    )
                return json.loads(str(raised.exception))["error"]

        with (
            self._concept_upstream(Response(status=404)) as upstream,
            TemporaryFile(mode="w+") as log,
        ):
            error = asyncio.run(read(upstream, log))
            log.seek(0)
            stderr = StringIO(log.read())
            self.assertTrue(records(stderr, "diagnostic"))
            return error, self._upstream_id(upstream), stderr, stderr

    def _assert_not_found_correlation(self, error, upstream_id, stream, diagnostics, marker):
        self.assertEqual(
            (error["code"], error["correlationId"], upstream_id), ("not_found", marker, marker)
        )
        (completion,) = records(stream)
        self.assertEqual(
            (
                completion["responseCode"],
                completion["correlationId"],
                completion["outboundRequests"],
            ),
            ("not_found", "[redacted]", 1),
        )
        self.assertNotIn(marker, diagnostics.getvalue())
        self.assertNotIn(marker, stream.getvalue())

    def _concept_upstream(self, reply):
        request = request_key(
            "evs",
            "GET",
            "/api/v1/concept/ncit_26.06e/C3262",
            {"include": ["minimal,synonyms,definitions,properties"]},
        )
        answer = Fixture("pinned-concept", (reply,))
        return FixtureServer(FixtureSet({request: answer}, {}))

    def _upstream_id(self, upstream):
        (arrival,) = upstream.log()
        self.assertEqual(arrival["fixture"], "pinned-concept")
        headers = {key.lower(): value for key, value in arrival["headers"].items()}
        return headers["x-correlation-id"]

    def _read_authorized_concept(self, reply, supplied, *, settings=None):
        async def resolve():
            return authority("get_concept")

        async def read(context):
            async with signed_in_app(context.settings, context, resolve) as client:
                headers = await initialize_http(client)
                self.assertEqual(
                    "Mcp-Session-Id" in headers, context.settings.http_sessions == "stateful"
                )
                response = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "resources/read",
                        "params": {
                            "uri": "ncit://concept/26.06e/C3262",
                            "_meta": {"correlationId": supplied},
                        },
                    },
                )
                response.raise_for_status()
                return response.json()

        with self._concept_upstream(reply) as upstream:
            settings = replace(settings or self.settings, evs_base_url=upstream.base_url("evs"))
            envelope = asyncio.run(read(Context(settings)))
            return envelope, self._upstream_id(upstream)


class ProtectedHTTPTest(ServerFixture):
    def test_modern_tool_results_keep_sdk_metadata_without_extra_result_keys(self):
        async def resolve():
            return authority("get_concept")

        async def scenario():
            async with signed_in_app(self.settings, self.context, resolve) as client:
                response = await modern_response(
                    client, "tools/call", name="get_concept", arguments=pinned(code="C3262")
                )
                result = http_result(response)
                self.assertEqual(
                    set(result), {"content", "structuredContent", "isError", "_meta", "resultType"}
                )
                self.assertEqual(result["structuredContent"]["code"], "C3262")
                self.assertEqual(
                    result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "nci-sip-mcp"
                )
                self.assertEqual(
                    (result["_meta"]["ttlMs"], result["_meta"]["cacheScope"]), (0, "private")
                )

        asyncio.run(scenario())

    def test_secured_discovery_is_private_without_hiding_capabilities(self):
        async def resolve():
            return authority("get_concept")

        async def scenario():
            async with signed_in_app(self.settings, self.context, resolve) as client:
                response = await modern_response(client, "server/discover")
                result = http_result(response)
                self.assertIn("2026-07-28", result["supportedVersions"])
                self.assertIn("tools", result["capabilities"])
                self.assertEqual((result["ttlMs"], result["cacheScope"]), (0, "private"))
                self.assertEqual(response.headers["cache-control"], "no-store")

        asyncio.run(scenario())
        self.assertEqual(self.evs.calls, [])

    def test_only_a_secured_call_hashes_the_codes_of_an_oversized_read(self):
        read = self.evs.get_concepts_by_codes

        def oversized(codes, release, include=""):
            if include != "minimal":
                raise UpstreamTooLargeError("too large")
            return read(codes, release, include)

        caller = authority("get_concept_neighborhood")
        for scope, shown in ((authority_scope(caller), False), (nullcontext(), True)):
            with (
                self.subTest(shown=shown),
                patch.object(self.evs, "get_concepts_by_codes", oversized),
                captured() as stream,
                scope,
            ):
                result = invoke(
                    self.context, "get_concept_neighborhood", terminology="ncit", code="C3262"
                )
            self.assertEqual(result["truncation"]["bound"], "upstream_cap")
            (warning,) = records(stream, "traverse_relations_too_large")
            self.assertEqual(len(warning["codes"]), 1)
            self.assertIs("C3262" in str(warning), shown, warning)

    def test_missing_or_malformed_targets_are_permission_refusals_before_validation(self):
        async def resolve():
            return authority("get_concept")

        async def scenario():
            async with signed_in_app(self.settings, self.context, resolve) as client:
                headers = await initialize_http(client)
                cases = (
                    ("tools/call", {}),
                    ("resources/read", {}),
                    ("prompts/get", {}),
                    ("resources/read", {"params": {"uri": None}}),
                    ("prompts/get", {"params": {"name": None}}),
                    ("resources/read", {"params": {"uri": 5}}),
                    ("prompts/get", {"params": {"name": []}}),
                )
                for method, fields in cases:
                    with self.subTest(method=method, fields=fields):
                        response = await client.post(
                            "/mcp",
                            headers=headers,
                            json={"jsonrpc": "2.0", "id": 2, "method": method, **fields},
                        )
                        response.raise_for_status()
                        payload = response.json()
                        expected = (
                            payload.get("result", {}).get("structuredContent", {})
                            if method == "tools/call"
                            else payload.get("error", {}).get("data", {})
                        )
                        self.assertEqual(
                            expected.get("error", {}).get("code"), "permission_denied", payload
                        )
                self.assertEqual(self.evs.calls, [])
                allowed = http_result(await concept_response(client, headers))
                self.assertEqual(allowed["structuredContent"]["code"], "C3262")

        asyncio.run(scenario())

    def test_stateless_requests_do_not_bind_unrelated_callers_to_one_principal(self):
        current = authority("get_concept")

        async def resolve():
            return current

        async def scenario():
            nonlocal current
            settings = replace(self.settings, http_sessions="stateless")
            async with http_app(settings, self.context, authority_resolver=resolve) as client:
                headers = await initialize_http(client)
                self.assertNotIn("Mcp-Session-Id", headers)
                first = http_result(await concept_response(client, headers))
                self.assertEqual(first["structuredContent"]["code"], "C3262")
                current = replace(current, principal=replace(current.principal, subject="other"))
                second = http_result(await concept_response(client, headers))
                self.assertEqual(second["structuredContent"]["code"], "C3262")
                current = replace(current, capabilities=frozenset())
                denied = http_result(await concept_response(client, headers))
                self.assertEqual(denied["structuredContent"]["error"]["code"], "permission_denied")

        asyncio.run(scenario())

    def test_session_cannot_reuse_another_issuer_or_tenants_release_pin(self):
        original = authority("get_concept")
        current = original

        async def resolve():
            return current

        async def scenario():
            nonlocal current
            async with signed_in_app(self.settings, self.context, resolve) as client:
                headers = await initialize_http(client)
                first = http_result(await concept_response(client, headers))
                self.assertEqual(first["structuredContent"]["code"], "C3262")
                before = list(self.evs.calls)
                for field in ("issuer", "subject", "tenant", "client"):
                    current = replace(
                        original, principal=replace(original.principal, **{field: "other"})
                    )
                    denied = http_result(await concept_response(client, headers))
                    self.assertEqual(
                        denied["structuredContent"]["error"]["code"], "permission_denied"
                    )
                    self.assertEqual(self.evs.calls, before)
                current = original
                retained = http_result(await concept_response(client, headers))
                self.assertEqual(
                    retained["structuredContent"]["provenance"]["release"],
                    first["structuredContent"]["provenance"]["release"],
                )

        asyncio.run(scenario())

    def test_http_content_and_refusals_disable_intermediary_caching(self):
        current = authority("get_concept")

        async def resolve():
            return current

        async def scenario():
            nonlocal current
            async with signed_in_app(self.settings, self.context, resolve) as client:
                headers = await initialize_http(client)
                allowed = await concept_response(client, headers, release="26.06e")
                self.assertEqual(http_result(allowed)["structuredContent"]["code"], "C3262")
                self.assertEqual(allowed.headers["cache-control"], "no-store")
                catalogue = await client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                )
                self.assertEqual(catalogue.headers["cache-control"], "no-store")
                self.assertEqual(
                    [row["name"] for row in http_result(catalogue)["tools"]], ["get_concept"]
                )
                # Legacy clients may ignore the extra MCP hints; HTTP still forbids storage.
                self.assertEqual(http_result(catalogue)["cacheScope"], "private")
                current = authority()
                denied = await concept_response(client, headers, release="26.06e")
                denied_result = http_result(denied)
                self.assertEqual(
                    set(denied_result),
                    {"content", "structuredContent", "isError", "_meta", "resultType"},
                )
                self.assertEqual(
                    denied_result["content"],
                    [
                        {
                            "type": "text",
                            "text": json.dumps(
                                denied_result["structuredContent"],
                                separators=(",", ":"),
                                sort_keys=True,
                            ),
                        }
                    ],
                )
                self.assertEqual(
                    denied_result["structuredContent"]["error"]["code"], "permission_denied"
                )
                self.assertEqual(denied.headers["cache-control"], "no-store")

        asyncio.run(scenario())


class CursorPermissionTest(ServerFixture):
    def test_a_replayed_or_tampered_cursor_cannot_grant_indexed_content(self):
        activate_sample(
            self.local_index,
            [concept("C1", "Kinase", active=True), concept("C2", "Kinase", active=True)],
        )
        arguments = pinned(query="Kinase", mode="semantic", limit=1)
        with authority_scope(authority("search_concepts")):
            first = invoke(self.context, "search_concepts", **arguments)
        self.assertEqual(len(first["results"]), 1)
        with authority_scope(authority("get_concept")):
            for cursor in (first["nextCursor"], "tampered"):
                denied = invoke(self.context, "search_concepts", **arguments, cursor=cursor)
                self.assertEqual(set(denied), {"error"})
                self.assertEqual(denied["error"]["code"], "permission_denied")
        with authority_scope(authority("search_concepts", policy_version="renewed")):
            second = invoke(
                self.context, "search_concepts", **arguments, cursor=first["nextCursor"]
            )
        self.assertNotEqual(
            first["results"][0]["concept"]["code"], second["results"][0]["concept"]["code"]
        )
