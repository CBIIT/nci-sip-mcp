"""The package version follows installed metadata, and a corrupt first read can be repaired."""

import importlib
import logging
import sys
import unittest
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from tempfile import TemporaryDirectory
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
        for case, acceptance_metadata in (
            ("readable acceptance metadata", b"Name: nci-sip-acceptance\nVersion: 9.9.9\n"),
            ("corrupt acceptance metadata", b"\xff"),
        ):
            with self.subTest(case=case), TemporaryDirectory() as directory:
                for name, metadata in (
                    ("nci_sip_mcp-1.2.3", b"Name: nci-sip-mcp\nVersion: 1.2.3\n"),
                    ("nci_sip_acceptance-9.9.9", acceptance_metadata),
                ):
                    dist = Path(directory) / f"{name}.dist-info"
                    dist.mkdir()
                    (dist / "METADATA").write_bytes(metadata)
                with (
                    patch.object(sys, "path", [directory, *sys.path]),
                    patch.dict(sys.modules),
                    patch.object(logging.getLogger("nci_sip_mcp"), "handlers", []),
                ):
                    del sys.modules["nci_sip_mcp"]
                    installed = importlib.import_module("nci_sip_mcp")
                    self.assertEqual(installed.__version__, "1.2.3")
                    self.assertNotIn("__getattr__", vars(installed))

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
