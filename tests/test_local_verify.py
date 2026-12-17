"""The contributor Verify command keeps the documented local gates in order."""

import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LocalVerifyTest(unittest.TestCase):
    def test_verify_composes_the_exact_commands_and_stops_on_failure(self):
        scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pdm"]["scripts"]
        self.assertEqual(
            scripts.get("verify"),
            {
                "composite": [
                    "pytest -n auto --dist worksteal",
                    "env -u NCI_SIP_ACCEPTANCE_PREPARE {pdm} run acceptance-selftest",
                    "pre-commit run --all-files",
                    (
                        "env NCI_SIP_ACCEPTANCE_SECURITY_SERVER="
                        "'python ../scripts/permissions_fixture.py' "
                        "NCI_SIP_ACCEPTANCE_PREPARE='nci-sip-mcp index-sample "
                        '$(cat "$NCI_SIP_ACCEPTANCE_INDEX_CODES")\' '
                        "{pdm} run acceptance -n 4 --dist worksteal --report=fixture.json"
                    ),
                    "acceptance-expected check acceptance/fixture.json",
                ],
            },
        )
        contributing = (ROOT / "CONTRIBUTING.md").read_text()
        ratchet = contributing.partition("### Complete fixture ratchet\n")[2]
        documented_command = ratchet.partition("```bash\n")[2].partition("\n```")[0]
        fixture_step = scripts["verify"]["composite"][3]
        self.assertEqual(
            fixture_step.removeprefix("env ").replace("{pdm}", "pdm", 1), documented_command
        )
