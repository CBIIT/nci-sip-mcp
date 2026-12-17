"""The release and preview workflows keep their exact release-notes contract."""

import unittest
from pathlib import Path

from fakes import workflow_yaml

WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
CHECKOUT = "actions/checkout@PIN"
PREVIEW_SCRIPT = """\
set -euo pipefail
base="${BASE_SHA:-$(git rev-parse refs/remotes/origin/main)}"
head="$(git rev-parse HEAD)"
pdm run python -m scripts.release_notes preview --base "$base" --head "$head" \\
  --repository-url "https://github.com/$REPOSITORY.git" | tee -a "$GITHUB_STEP_SUMMARY"
"""
GROUP = "release-notes-preview-${{ github.event.pull_request.number || github.ref }}"
HEAD_REF = "${{ github.event.pull_request.head.sha || github.sha }}"
SUMMARY_STEP = {
    "name": "Summary",
    "if": "${{ !cancelled() }}",
    "env": {
        "SKIPPED": "${{ steps.guard.outputs.skip }}",
        "OUTCOME": "${{ steps.release.outcome }}",
        "DRAFT": "${{ steps.draft.outcome }}",
        "RELEASED": "${{ steps.release.outputs.released }}",
        "TAG": "${{ steps.release.outputs.tag }}",
    },
    "run": """\
{
  echo "## Release"
  echo
  if [ "$SKIPPED" = "true" ]; then
    echo "Skipped: main has moved past the validated commit. The CI run of the newer commit releases it."
  elif [ "$OUTCOME" != "success" ] || [ "$DRAFT" = "failure" ]; then
    echo "The release step did not succeed; read the log. If the tag was not pushed, start"
    echo "the workflow by hand. If it was pushed,"
    echo "check whether its draft exists (\\`gh release view <tag>\\`); a failed request may"
    echo "still have created it. If none exists, check the tag out in a clean clone and run"
    echo "\\`pdm run python -m scripts.release_notes recover <tag> --repository <owner/repo>\\`,"
    echo "then dispatch Release with retry_image_tag=<tag> while the tag is main's tip."
  elif [ "$RELEASED" = "true" ]; then
    echo "Tagged **$TAG**; its GitHub release stays a draft until the publish release job succeeds."
  else
    echo "No release: no \\`feat\\`, \\`fix\\`, \\`perf\\` or breaking (\\`!\\`) commit since the last tag."
  fi
} >> "$GITHUB_STEP_SUMMARY"
""",  # noqa: E501
}


def load(name):
    return workflow_yaml((WORKFLOWS / name).read_text(encoding="utf-8"))


class ReleaseWorkflowTest(unittest.TestCase):
    def test_notes_are_prepared_before_the_tag_with_no_token_and_recovery_names_the_command(self):
        steps = load("release.yml")["jobs"]["release"]["steps"]
        names = [step["name"] for step in steps]
        prepare = [step for step in steps if step["name"] == "Prepare release notes"]
        [summary] = [step for step in steps if step["name"] == "Summary"]

        self.assertEqual(
            prepare,
            [
                {
                    "name": "Prepare release notes",
                    "if": "steps.guard.outputs.skip == 'false'",
                    "run": "pdm run python -m scripts.release_notes prepare",
                }
            ],
        )
        self.assertEqual(names.index("Prepare release notes") + 1, names.index("Semantic release"))
        self.assertEqual(summary, SUMMARY_STEP)


class PreviewWorkflowTest(unittest.TestCase):
    def test_the_preview_is_read_only_and_reaches_no_publication(self):
        self.maxDiff = None
        self.assertTrue((WORKFLOWS / "release-notes-preview.yml").is_file())
        self.assertEqual(
            load("release-notes-preview.yml"),
            {
                "name": "Release notes preview",
                True: {
                    "pull_request": {
                        "types": ["opened", "edited", "reopened", "synchronize"],
                        "branches": ["main"],
                    },
                    "workflow_dispatch": {
                        "inputs": {
                            "title": {
                                "description": "Title of the squash commit (body is blank)",
                                "required": True,
                                "type": "string",
                            }
                        }
                    },
                },
                "concurrency": {
                    "group": GROUP,
                    "cancel-in-progress": True,
                },
                "permissions": {},
                "jobs": {
                    "preview": {
                        "name": "release notes preview",
                        "runs-on": "ubuntu-24.04",
                        "timeout-minutes": 15,
                        "permissions": {"contents": "read"},
                        "steps": [
                            {
                                "name": "Check out the candidate",
                                "uses": CHECKOUT,
                                "with": {
                                    "ref": HEAD_REF,
                                    "fetch-depth": 0,
                                    "persist-credentials": False,
                                },
                            },
                            {
                                "name": "Set up release tooling",
                                "uses": "$/.github/actions/setup",
                                "with": {"release-only": "true"},
                            },
                            {
                                "name": "Preview the release notes",
                                "env": {
                                    "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
                                    "RELEASE_PREVIEW_TITLE": (
                                        "${{ github.event.pull_request.title || inputs.title }}"
                                    ),
                                    "REPOSITORY": "${{ github.repository }}",
                                },
                                "run": PREVIEW_SCRIPT,
                            },
                        ],
                    }
                },
            },
        )


if __name__ == "__main__":
    unittest.main()
