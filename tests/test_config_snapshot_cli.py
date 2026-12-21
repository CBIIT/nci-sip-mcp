"""The optional snapshot reflects the settings used by the selected serving process."""

import hashlib
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nci_sip_mcp.cli import main


class ConfigurationSnapshotCLITest(unittest.TestCase):
    def test_snapshot_captures_cli_override_and_is_removed_after_serving(self):
        observed = []
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"

            def serve(settings, _context):
                snapshot = json.loads(path.read_bytes())
                observed.append(snapshot)
                self.assertEqual(
                    set(snapshot),
                    {
                        "schema",
                        "instance",
                        "captured_at",
                        "package_version",
                        "settings",
                        "revision",
                    },
                )
                self.assertEqual(snapshot["schema"], 1)
                self.assertEqual(
                    datetime.fromisoformat(snapshot["captured_at"]).utcoffset(), timedelta(0)
                )
                self.assertEqual(snapshot["settings"]["transport"]["value"], settings.transport)
                self.assertEqual(
                    snapshot["settings"]["timeout_seconds"]["value"], settings.timeout_seconds
                )
                body = {key: value for key, value in snapshot.items() if key != "revision"}
                expected = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
                self.assertEqual(snapshot["revision"], expected)
                return 0

            with (
                patch.dict(
                    os.environ,
                    {
                        "NCI_SIP_TIMEOUT_SECONDS": "17",
                        "NCI_SIP_EVS_MAX_ATTEMPTS": "10",
                        "NCI_SIP_DATA_DIR": str(path.parent / "index"),
                    },
                    clear=True,
                ),
                patch(
                    "sys.argv",
                    [
                        "nci-sip-mcp",
                        "serve",
                        "--transport",
                        "streamable-http",
                        "--configuration-snapshot",
                        str(path),
                    ],
                ),
                patch("nci_sip_mcp.cli._serve", side_effect=serve),
                patch("nci_sip_mcp.cli.configure_logging"),
                self.assertLogs("nci_sip_mcp.context", level="WARNING") as warnings,
            ):
                self.assertEqual(main(), 0)
            self.assertFalse(path.exists())
        self.assertEqual(observed[0]["settings"]["transport"]["origin"], "cli")
        self.assertEqual(observed[0]["settings"]["timeout_seconds"]["origin"], "environment")
        self.assertEqual(
            observed[0]["settings"]["evs_max_attempts"], {"value": 10, "origin": "environment"}
        )
        self.assertEqual(
            observed[0]["settings"]["evs_effective_max_attempts"], {"value": 2, "origin": "derived"}
        )
        (warning,) = [json.loads(row.getMessage()) for row in warnings.records]
        self.assertEqual(
            {
                key: warning[key]
                for key in ("event", "setting", "requestedMaxAttempts", "effectiveMaxAttempts")
            },
            {
                "event": "evs_retry_attempts_capped",
                "setting": "NCI_SIP_EVS_MAX_ATTEMPTS",
                "requestedMaxAttempts": 10,
                "effectiveMaxAttempts": 2,
            },
        )

    def test_existing_snapshot_is_preserved_and_server_does_not_start(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"
            path.write_text("existing target")
            output = io.StringIO()
            with (
                patch.dict(os.environ, {}, clear=True),
                patch("sys.argv", ["nci-sip-mcp", "serve", "--configuration-snapshot", str(path)]),
                patch("nci_sip_mcp.cli.Context"),
                patch("nci_sip_mcp.cli._serve", side_effect=AssertionError("must not start")),
                patch("nci_sip_mcp.cli.configure_logging"),
                redirect_stderr(output),
                redirect_stdout(output),
            ):
                self.assertEqual(main(), 1)
            self.assertEqual(path.read_text(), "existing target")
            self.assertIn("internal_error", output.getvalue())

    def test_snapshot_refuses_an_installed_version_that_can_form_a_user_agent(self):
        version = "1!2.3.4"
        stderr = io.StringIO()
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"
            data_dir = str(path.parent / "index")
            with (
                patch.dict(os.environ, {"NCI_SIP_DATA_DIR": data_dir}, clear=True),
                patch("sys.argv", ["nci-sip-mcp", "serve", "--configuration-snapshot", str(path)]),
                patch("nci_sip_mcp.traffic_identity.version", return_value=version),
                patch("nci_sip_mcp.config_snapshot.__version__", version),
                patch("nci_sip_mcp.cli._serve", return_value=0) as serve,
                patch("nci_sip_mcp.cli.configure_logging"),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 1)
            self.assertFalse(path.exists())
        serve.assert_not_called()
        error = json.loads(stderr.getvalue())["error"]
        self.assertEqual(error["code"], "internal_error")
        self.assertEqual(
            error["message"],
            "ValueError: Invalid configuration identity. Fix the cause named and rerun.",
        )

    def test_snapshot_publishes_uppercase_installed_version_unchanged(self):
        version = "0.0.0+Build.A1"
        observed = []
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"

            def serve(_settings, _context):
                observed.append(json.loads(path.read_bytes())["package_version"])
                return 0

            with (
                patch.dict(
                    os.environ, {"NCI_SIP_DATA_DIR": str(path.parent / "index")}, clear=True
                ),
                patch("sys.argv", ["nci-sip-mcp", "serve", "--configuration-snapshot", str(path)]),
                patch("nci_sip_mcp.traffic_identity.version", return_value=version),
                patch("nci_sip_mcp.config_snapshot.__version__", version),
                patch("nci_sip_mcp.cli._serve", side_effect=serve),
                patch("nci_sip_mcp.cli.configure_logging"),
            ):
                self.assertEqual(main(), 0)
        self.assertEqual(observed, [version])
