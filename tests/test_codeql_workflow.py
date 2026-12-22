"""The checked-in CodeQL workflow defines both analysis jobs and their authority."""

import unittest
from pathlib import Path

from fakes import external_action_pins, workflow_yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/codeql.yml"


class CodeQLWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(
            WORKFLOW.is_file(), "CodeQL advanced setup needs .github/workflows/codeql.yml"
        )
        self.text = WORKFLOW.read_text()
        self.workflow = workflow_yaml(self.text)

    def test_scans_every_default_pr_event_main_pushes_and_the_weekly_schedule(self):
        self.assertEqual(
            self.workflow[True],
            {
                "pull_request": None,
                "push": {"branches": ["main"]},
                "schedule": [{"cron": "53 6 * * 1"}],
            },
        )

    def test_both_languages_run_with_job_scoped_permissions_and_default_queries(self):
        self.assertEqual(
            {key: value for key, value in self.workflow.items() if key is not True},
            {
                "name": "CodeQL",
                "permissions": {},
                "jobs": {
                    "analyze": {
                        "name": "Analyze (${{ matrix.language }})",
                        "runs-on": "ubuntu-24.04",
                        "permissions": {"contents": "read", "security-events": "write"},
                        "strategy": {
                            "fail-fast": False,
                            "matrix": {"language": ["actions", "python"]},
                        },
                        "steps": [
                            {
                                "uses": "actions/checkout@PIN",
                                "with": {"persist-credentials": False},
                            },
                            {
                                "uses": "github/codeql-action/init@PIN",
                                "with": {
                                    "languages": "${{ matrix.language }}",
                                    "build-mode": "none",
                                },
                            },
                            {"uses": "github/codeql-action/analyze@PIN"},
                        ],
                    }
                },
            },
        )

    def test_analyze_uses_the_same_codeql_release_as_init(self):
        pins = {
            identity: (sha, version) for identity, sha, version in external_action_pins(self.text)
        }
        self.assertEqual(pins["github/codeql-action/analyze"], pins["github/codeql-action/init"])
