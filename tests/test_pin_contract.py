"""Test-only pin readers; independent workflow expectations keep every non-pin value."""

import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP_ROOT_NAMES = ("pdm", "hishel", "unearth", "virtualenv")


def bootstrap_roots():
    text = (ROOT / "container/pdm-bootstrap-requirements.txt").read_text()
    pins = dict(re.findall(r"^([A-Za-z0-9_.-]+)==([^\s=]+) \\$", text, re.MULTILINE))
    return {name: pins[name] for name in BOOTSTRAP_ROOT_NAMES}


def workflow_yaml(text):
    """Normalize only external uses SHAs, never identities, commands or other fields."""
    return normalize_action_pins(yaml.safe_load(text))


def normalize_action_pins(value):
    if isinstance(value, list):
        return [normalize_action_pins(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: normalize_action_pins(item) for key, item in value.items()}
    if "uses" in result:
        result["uses"] = normalized_action(result["uses"])
    return result


def normalized_action(action):
    if isinstance(action, str) and not action.startswith(("./", "$/")):
        match = re.fullmatch(r"([^@\s]+)@([a-f0-9]{40})", action)
        if match is None:
            raise AssertionError(f"External action must have a full SHA: {action}")
        return match[1] + "@PIN"
    return action


def action_nodes(node):
    """Visit every YAML uses scalar, including flow mappings; not uses text inside scripts."""
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if key.value == "uses":
                yield value
            else:
                yield from action_nodes(value)
    elif isinstance(node, yaml.SequenceNode):
        for value in node.value:
            yield from action_nodes(value)


def external_action_pins(text):
    pins = []
    for node in action_nodes(yaml.compose(text)):
        action = node.value
        if action.startswith(("./", "$/")):
            continue
        match = re.fullmatch(r"([^@\s]+)@([a-f0-9]{40})", action)
        comment = text[node.end_mark.index :].splitlines()[0]
        version = re.fullmatch(r"\s+# (v[0-9]+(?:\.[0-9]+){2}(?:-[A-Za-z0-9.-]+)?)\s*", comment)
        if match is None or version is None:
            raise AssertionError(f"External action needs a full SHA and version comment: {action}")
        identity = match[1]
        if not (
            identity.startswith(("actions/", "pdm-project/"))
            or identity in {"ossf/scorecard-action", "github/codeql-action/upload-sarif"}
        ):
            raise AssertionError(f"Unapproved action identity: {identity}")
        pins.append((identity, match[2], version[1]))
    return pins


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
            ("github/codeql-action/analyze@" + "a" * 40, " # v1.2.3"),
            ("ossf/other-action@" + "a" * 40, " # v1.2.3"),
        ):
            with self.subTest(action=action, comment=comment), self.assertRaises(AssertionError):
                external_action_pins("uses: " + action + comment + "\n")
