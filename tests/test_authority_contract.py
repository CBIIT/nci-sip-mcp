"""Held authority records have an independent immutable-field contract."""

import unittest
from dataclasses import FrozenInstanceError, replace

from nci_sip_mcp.permissions import Authority, Principal


class HeldAuthorityTest(unittest.TestCase):
    def test_held_authority_fields_cannot_be_reassigned(self):
        """Given a held policy snapshot, reassignment of each field is refused."""
        snapshot = Authority(
            Principal("https://issuer.example", "subject"),
            frozenset({"get_concept"}),
            "policy-1",
            1060,
        )
        changes = {
            "principal": replace(snapshot.principal, subject="other"),
            "capabilities": frozenset({"get_data_element"}),
            "policy_version": "policy-2",
            "expires_at": 1000,
        }
        for field, value in changes.items():
            with self.subTest(field=field), self.assertRaises(FrozenInstanceError):
                setattr(snapshot, field, value)
