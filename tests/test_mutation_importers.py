"""Definition mutations retain consumers whose calls execute no owner-module line."""

import tempfile
import unittest
from pathlib import Path

from scripts.validation.mutation_gate import changed_routes, manifest_data
from scripts.validation.mutation_source import candidates

SUBJECT = "src/nci_sip_mcp/results.py"
RECORDED_FALLBACK = """from typing import Literal, TypedDict

class Fallback(TypedDict):
    reason: Literal["upstream_unavailable"]
    message: str
"""
RECORDED_KEY = {
    "file": SUBJECT,
    "qualname": "Fallback",
    "operator": "string:key-mode-setting",
    "site": "/body/0/annotation/0/slice/0",
    "context": "f91e13a5237d0d1bc524cf4063b266116fc945e6c643fb6f8c66514fb8514c7e",
    "original": "c1da5e5285242a1d6aafdbec3805e02f542b31f5dd5a8baa4d5533da12f6772b",
    "mutated": "fdd5ce4eb270baaa6df9e4d36d174538d4516851e562af8cf1d5cb01b76625b5",
}


def write_sources(root, files):
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)


class DirectImporterSelectionTest(unittest.TestCase):
    def test_absolute_module_identity_distinguishes_relative_test_helpers(self):
        cases = (
            (
                "src/nci_sip_mcp/results.py",
                "from nci_sip_mcp import results\n",
                "from .nci_sip_mcp import results\n",
                "tests/nci_sip_mcp/results.py",
            ),
            (
                "acceptance/src/nci_sip_acceptance/__init__.py",
                "import nci_sip_acceptance\n",
                "from . import nci_sip_acceptance\n",
                "tests/nci_sip_acceptance/__init__.py",
            ),
            (
                "scripts/example.py",
                "from scripts.example import FLAG\n",
                "from .scripts.example import FLAG\n",
                "tests/scripts/example.py",
            ),
        )
        for subject, absolute, relative, shadow in cases:
            with self.subTest(subject=subject), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = "FLAG = True\n"
                write_sources(
                    root,
                    {
                        subject: source,
                        shadow: source,
                        "tests/__init__.py": "",
                        "tests/reader_test.py": absolute,
                        "tests/test_relative.py": relative,
                    },
                )
                mutant = next(
                    item
                    for item in candidates(subject, source.encode())[0]
                    if item.operator == "boolean:literal"
                )
                record = manifest_data(root, [mutant], {}, 30)["mutants"][0]
                self.assertEqual(record["selected"], {"unit": ["tests/reader_test.py"]})

    def test_recorded_fallback_key_reaches_direct_schema_consumers_in_each_domain(self):
        # Given the recorded alias mutation and only incidental runtime owners,
        # when the runner receives its manifest, then direct readers also run.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_sources(
                root,
                {
                    SUBJECT: RECORDED_FALLBACK,
                    "tests/test_registry.py": "from nci_sip_mcp import results\n",
                    "tests/test_indirect.py": "from nci_sip_mcp import registry\n",
                    "src/nci_sip_mcp/registry.py": "from . import results\n",
                    "tests/helper.py": "from nci_sip_mcp import results\n",
                    "acceptance/selftests/test_schema.py": "import nci_sip_mcp.results as r\n",
                    "acceptance/tests/test_schema.py": "from nci_sip_mcp.results import Fallback\n",
                },
            )
            found, _ = candidates(SUBJECT, RECORDED_FALLBACK.encode())
            mutant = next(item for item in found if item.key() == RECORDED_KEY)
            incidental = "tests/test_incidental.py::test_value"
            mapping = {"unit": {SUBJECT: {4: ["", f"{incidental}|run"]}}}
            record = manifest_data(root, [mutant], mapping, 30)["mutants"][0]
            self.assertEqual(
                record["selected"],
                {
                    "unit": [incidental, "tests/test_registry.py"],
                    "selftest": ["selftests/test_schema.py"],
                    "fixture": ["tests/test_schema.py"],
                },
            )
            broad = manifest_data(root, [mutant], {"unit": {SUBJECT: {4: [""]}}}, 30)
            self.assertEqual(broad["mutants"][0]["selected"]["unit"], [])

    def test_definition_headers_expand_but_function_and_lambda_bodies_stay_precise(self):
        source = (
            "from dataclasses import dataclass\n"
            "@dataclass(frozen=True)\n"
            "class Settings:\n"
            "    enabled: bool = True\n"
            "    def method(self, flag=True):\n"
            "        return flag or True\n"
            "answer = lambda: True\n"
            "async def check(flag=True):\n"
            "    return flag or True\n"
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_sources(
                root, {SUBJECT: source, "tests/test_reader.py": "from nci_sip_mcp import results\n"}
            )
            found, _ = candidates(SUBJECT, source.encode())
            mutants = [item for item in found if item.operator == "boolean:literal"]
            owner = "tests/test_runtime.py::test_value"
            mapping = {"unit": {SUBJECT: {line: [f"{owner}|run"] for line in range(1, 10)}}}
            records = manifest_data(root, mutants, mapping, 30)["mutants"]
            self.assertEqual({row["line"] for row in records}, {2, 4, 5, 6, 7, 8, 9})
            for row in records:
                expected = [owner]
                if row["line"] in {2, 4, 5, 8}:
                    expected = ["tests/test_reader.py", owner]
                with self.subTest(line=row["line"]):
                    self.assertEqual(row["selected"], {"unit": expected})

    def test_module_selection_retains_only_changed_owners_for_per_test_measurement(self):
        selected = {
            "unit": ["tests/test_reader.py", "tests/test_old.py::test_case[value]"],
            "selftest": ["selftests/test_reader.py"],
            "fixture": ["tests/test_reader.py"],
        }
        changed = {
            "tests/test_reader.py::Cases::test_value",
            "tests/test_old.py::test_case",
            "acceptance/selftests/test_reader.py::test_value",
            "acceptance/tests/test_reader.py::test_value",
            "tests/test_unselected.py::test_value",
        }
        self.assertEqual(
            changed_routes(selected, changed),
            {
                "unit": [
                    "tests/test_old.py::test_case[value]",
                    "tests/test_reader.py::Cases::test_value",
                ],
                "selftest": ["selftests/test_reader.py::test_value"],
                "fixture": ["tests/test_reader.py::test_value"],
            },
        )
