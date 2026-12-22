"""Test-only pin readers; independent workflow expectations keep every non-pin value."""

import subprocess
import unittest
from pathlib import Path

from fakes import external_action_pins, workflow_yaml

ROOT = Path(__file__).resolve().parents[1]


class ActionPinContractTest(unittest.TestCase):
    def test_every_tracked_yaml_action_has_consistent_sha_and_version_by_full_identity(self):
        """Scan parsed uses in all tracked YAML, not scripts, remote Actions or untracked files."""
        paths = subprocess.check_output(
            ["git", "ls-files", "*.yml", "*.yaml"],  # noqa: S607 - fixed repository inventory.
            cwd=ROOT,
            text=True,
        ).splitlines()
        found = {}
        for name in paths:
            for identity, sha, version in external_action_pins((ROOT / name).read_text()):
                self.assertEqual(found.setdefault(identity, (sha, version)), (sha, version), name)
        self.assertTrue(found)

    def test_normalization_preserves_identity_and_every_non_pin_property(self):
        text = "steps:\n  - uses: github/codeql-action/upload-sarif@" + "a" * 40 + "\n"
        text += "    with: {sarif_file: results.sarif}\n    if: always()\n"
        self.assertEqual(
            workflow_yaml(text),
            {
                "steps": [
                    {
                        "uses": "github/codeql-action/upload-sarif@PIN",
                        "with": {"sarif_file": "results.sarif"},
                        "if": "always()",
                    }
                ]
            },
        )

    def test_full_sha_comment_and_exact_privileged_identity_are_required(self):
        for action, comment in (
            ("actions/checkout@" + "a" * 39, " # v1.2.3"),
            ("actions/checkout@" + "a" * 41, " # v1.2.3"),
            ("actions/checkout@" + "a" * 40, ""),
            ("actions/checkout@" + "a" * 40, " # v1.2.3junk"),
            ("github/codeql-action/autobuild@" + "a" * 40, " # v1.2.3"),
            ("ossf/other-action@" + "a" * 40, " # v1.2.3"),
        ):
            with self.subTest(action=action, comment=comment), self.assertRaises(AssertionError):
                external_action_pins("uses: " + action + comment + "\n")
