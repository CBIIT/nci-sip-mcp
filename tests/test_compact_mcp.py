"""Compact requests cross the same SDK boundary as typed requests."""

import json
import os
import time
from dataclasses import replace
from unittest.mock import patch

from jsonschema import Draft202012Validator

from fakes import captured, records
from nci_sip_mcp.config import Settings
from nci_sip_mcp.permissions import Authority, Principal
from test_server import ServerFixture, isolated_admission, pinned


class CompactToolTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(isolated_admission())
        with patch.dict(os.environ, {"NCI_SIP_MCP_TOOL_MODE": "compact"}, clear=True):
            self.settings = replace(Settings.from_env(), data_dir=self.settings.data_dir)

    def test_only_dispatch_is_listed_and_native_calls_are_platform_errors(self):
        async def interact(client):
            return await client.list_tools(), await client.call_tool(
                "get_concept", pinned(code="C3262")
            )

        listing, refused = self.session(interact)
        self.assertEqual([tool.name for tool in listing.tools], ["call_tool"])
        self.assertTrue(refused.is_error)
        self.assertEqual(refused.structured_content["error"]["code"], "invalid_request")
        self.assertEqual(self.evs.calls, [])
        schema = Draft202012Validator(listing.tools[0].output_schema)
        self.assertTrue(schema.is_valid(refused.structured_content))
        self.assertFalse(schema.is_valid({"error": {"code": "not_a_platform_code"}}))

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
