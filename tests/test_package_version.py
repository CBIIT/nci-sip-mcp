"""The package version follows installed metadata, and a corrupt first read can be repaired."""

import importlib
import unittest
from importlib.metadata import PackageNotFoundError
from unittest.mock import patch

import nci_sip_mcp

BAD = UnicodeDecodeError("utf-8", b"private-\xff-canary", 8, 9, "invalid start byte")


class PackageVersionTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(importlib.reload, nci_sip_mcp)

    def reload_with(self, installed):
        with patch("importlib.metadata.version", side_effect=installed):
            importlib.reload(nci_sip_mcp)
            return nci_sip_mcp.__version__

    def test_version_is_the_installed_distribution_version(self):
        versions = {"nci-sip-mcp": "1.2.3", "nci-sip-acceptance": "9.9.9"}
        self.assertEqual(self.reload_with(versions.__getitem__), "1.2.3")
        self.assertNotIn("__getattr__", vars(nci_sip_mcp))

    def test_a_missing_distribution_fails_the_import(self):
        def missing(name):
            raise PackageNotFoundError(name)

        with self.assertRaises(PackageNotFoundError):
            self.reload_with(missing)

    def test_corrupt_metadata_fails_a_reload_and_leaves_no_stale_version(self):
        self.reload_with(lambda name: "1.2.3")

        with (
            patch("importlib.metadata.version", side_effect=BAD),
            self.assertRaises(UnicodeDecodeError),
        ):
            importlib.reload(nci_sip_mcp)

        self.assertNotIn("__version__", vars(nci_sip_mcp))

    def test_corrupt_first_import_defers_error_and_valid_reload_restores_lookup(self):
        nci_sip_mcp.__dict__.pop("__version__", None)
        with patch("importlib.metadata.version", side_effect=BAD):
            importlib.reload(nci_sip_mcp)
            self.assertNotIn("__version__", vars(nci_sip_mcp))
            with self.assertRaises(UnicodeDecodeError):
                _ = nci_sip_mcp.__version__
            with self.assertRaisesRegex(AttributeError, "no attribute 'other'"):
                _ = nci_sip_mcp.other

        self.assertEqual(self.reload_with(lambda name: "7.7.7"), "7.7.7")
        del nci_sip_mcp.__version__
        self.assertFalse(hasattr(nci_sip_mcp, "__version__"))
