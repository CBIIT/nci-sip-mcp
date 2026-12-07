"""Held authority records and MCP resource grants have independent caller contracts."""

import asyncio
import json
import unittest
from dataclasses import FrozenInstanceError, replace
from unittest.mock import patch

from mcp.client import Client
from mcp.shared.exceptions import MCPError

from fakes import code_map
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.release import RegistryState
from nci_sip_mcp.server import create_mcp
from test_permissions import authority
from test_server import ServerFixture


class HeldAuthorityTest(unittest.TestCase):
    def test_held_authority_fields_cannot_be_reassigned(self):
        """Given a held policy snapshot, reassignment of each field is refused."""
        snapshot = authority("get_concept", expires_at=1060)
        changes = {
            "principal": replace(snapshot.principal, subject="other"),
            "capabilities": frozenset({"get_data_element"}),
            "policy_version": "policy-2",
            "expires_at": 1000,
        }
        for field, value in changes.items():
            with self.subTest(field=field), self.assertRaises(FrozenInstanceError):
                setattr(snapshot, field, value)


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
                ("identifier",),
                "known",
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
                return_value=RegistryState("known", "2026-07-01T22:19", "distribution"),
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
