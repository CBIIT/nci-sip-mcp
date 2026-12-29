"""CI compares Dockerfile layers with the same build inputs and keeps failures visible."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from fakes import workflow_yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/image-size/action.yml"
CONDITION = "github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch'"
BASE = "${{ github.event.pull_request.base.sha || inputs.base_sha }}"
COMMAND = """\
set -euo pipefail
directory="$RUNNER_TEMP/image-size-$NAME"
mkdir -p "$directory"
# A base from before the index package came from PyPI copies a file that no longer exists.
git show "$BASE_SHA:$DOCKERFILE" | sed '/terminology-index\\.txt/d' > "$directory/Dockerfile"
version="$(pdm run python -c \\
  'from importlib.metadata import version; print(version("nci-sip-mcp"))')"
docker build --platform linux/amd64 --load \\
  --build-arg "SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)" \\
  --build-arg "VERSION=$version" --build-arg "REVISION=$(git rev-parse HEAD)" \\
  --build-arg "SOURCE=https://github.com/$GITHUB_REPOSITORY" \\
  -f "$directory/Dockerfile" -t "nci-si-size-$NAME:before" "$CONTEXT"
before="$(docker image inspect --format '{{.Size}}' "nci-si-size-$NAME:before")"
after="$(docker image inspect --format '{{.Size}}' "$IMAGE")"
jq -n --arg image "$IMAGE" --arg dockerfile "$DOCKERFILE" \\
  --arg base "$BASE_SHA" --arg head "$GITHUB_SHA" \\
  --argjson before "$before" --argjson after "$after" \\
  '{image: $image, dockerfile: $dockerfile, base: $base, head: $head,
    beforeBytes: $before, afterBytes: $after, changeBytes: ($after - $before)}' \\
  > "$directory/sizes.json"
{
  echo '## Dockerfile size comparison (same current build inputs)'
  echo '```json'
  cat "$directory/sizes.json"
  echo '```'
} >> "$GITHUB_STEP_SUMMARY"
"""


class ImageSizeComparisonTest(unittest.TestCase):
    def test_server_smoke_checks_that_runtime_cannot_import_pip(self):
        action = yaml.safe_load((ROOT / ".github/actions/image/action.yml").read_text())
        self.assertEqual(
            [
                step
                for step in action["runs"]["steps"]
                if step.get("name") == "Require a runtime without pip"
            ],
            [
                {
                    "name": "Require a runtime without pip",
                    "shell": "bash",
                    "run": "docker run --rm --platform linux/amd64 --network none --read-only "
                    "--cap-drop=ALL --security-opt=no-new-privileges "
                    "--entrypoint /opt/venv/bin/python nci-sip-mcp:verified "
                    "-c 'import importlib.util; "
                    'assert importlib.util.find_spec("pip") is None\'\n',
                }
            ],
        )

    def test_ci_compares_all_three_images_only_on_pr_or_branch_dispatch(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        expected = {
            "image": [("server", "nci-sip-mcp:verified", ".", "Dockerfile")],
            "companions": [
                (
                    "docs",
                    "nci-si-docs:local",
                    "tmp/companion-context/docs",
                    "container/Docs.Dockerfile",
                ),
                (
                    "admin",
                    "nci-si-admin:local",
                    "tmp/companion-context/admin",
                    "container/Admin.Dockerfile",
                ),
            ],
        }
        for job, rows in expected.items():
            with self.subTest(job=job):
                self.assertEqual(
                    [
                        step
                        for step in jobs[job]["steps"]
                        if step.get("uses") == "$/.github/actions/image-size"
                    ],
                    [
                        {
                            "uses": "$/.github/actions/image-size",
                            "if": CONDITION,
                            "with": {
                                "name": name,
                                "image": image,
                                "context": context,
                                "dockerfile": dockerfile,
                                "base-sha": BASE,
                            },
                        }
                        for name, image, context, dockerfile in rows
                    ],
                )

    def test_comparison_action_keeps_exact_inputs_commands_and_evidence(self):
        self.assertEqual(
            workflow_yaml(ACTION.read_text()),
            {
                "name": "Compare Dockerfile image sizes",
                "description": (
                    "Build the base Dockerfile with current inputs and report both image sizes."
                ),
                "inputs": {
                    name: {"description": description, "required": True}
                    for name, description in (
                        ("name", "Evidence name: server, docs or admin"),
                        ("image", "Already built candidate image"),
                        ("context", "Candidate build context"),
                        ("dockerfile", "Tracked Dockerfile path"),
                        ("base-sha", "Base commit for the Dockerfile comparison"),
                    )
                },
                "runs": {
                    "using": "composite",
                    "steps": [
                        {
                            "name": "Compare the base Dockerfile with the candidate",
                            "shell": "bash",
                            "env": {
                                "NAME": "${{ inputs.name }}",
                                "IMAGE": "${{ inputs.image }}",
                                "CONTEXT": "${{ inputs.context }}",
                                "DOCKERFILE": "${{ inputs.dockerfile }}",
                                "BASE_SHA": "${{ inputs.base-sha }}",
                            },
                            "run": COMMAND,
                        },
                        {
                            "uses": "actions/upload-artifact@PIN",
                            "with": {
                                "name": "image-size-${{ inputs.name }}",
                                "path": (
                                    "${{ runner.temp }}/image-size-${{ inputs.name }}/sizes.json"
                                ),
                                "if-no-files-found": "error",
                                "retention-days": 30,
                            },
                        },
                    ],
                },
            },
        )

    def test_comparison_reports_sizes_and_delta_without_hiding_engine_failures(self):
        for failure in ("none", "build", "inspect"):
            with self.subTest(failure=failure), TemporaryDirectory() as directory:
                result = self.run_comparison(directory, failure)
                evidence = Path(directory) / "image-size-server/sizes.json"
                if failure != "none":
                    self.assertEqual(result.returncode, 23, result.stderr)
                    self.assertFalse(evidence.exists())
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    (Path(directory) / "image-size-server/Dockerfile").read_text(),
                    "FROM base\nCOPY dist/*.whl /build/\n",
                )
                expected = {
                    "image": "candidate",
                    "dockerfile": "Dockerfile",
                    "base": "base",
                    "head": "head",
                    "beforeBytes": 1000,
                    "afterBytes": 800,
                    "changeBytes": -200,
                }
                self.assertEqual(json.loads(evidence.read_text()), expected)
                summary = (Path(directory) / "summary.md").read_text()
                self.assertEqual(
                    summary,
                    "## Dockerfile size comparison (same current build inputs)\n"
                    "```json\n" + evidence.read_text() + "```\n",
                )

    def run_comparison(self, directory, failure):
        command = yaml.safe_load(ACTION.read_text())["runs"]["steps"][0]["run"]
        doubles = """\
git() {
  if [ "$1" = show ]; then
    printf '%s\\n' 'FROM base' 'COPY dist/terminology-index.txt /build/' \\
      'RUN pip install -r terminology-index.txt' 'COPY dist/*.whl /build/'
  else
    echo fixture
  fi
}
pdm() { echo 1.0; }
docker() {
  if [ "$1" = "$FAILURE" ] || { [ "$1" = image ] && [ "$FAILURE" = inspect ]; }; then
    return 23
  fi
  if [ "$1" = image ]; then
    if [ "$5" = candidate ]; then echo 800; else echo 1000; fi
  fi
}
"""
        return subprocess.run(  # noqa: S603 - exact workflow with controlled offline engine results
            ["/bin/bash", "-c", doubles + command],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=os.environ
            | {
                "RUNNER_TEMP": directory,
                "NAME": "server",
                "IMAGE": "candidate",
                "CONTEXT": ".",
                "DOCKERFILE": "Dockerfile",
                "BASE_SHA": "base",
                "GITHUB_SHA": "head",
                "GITHUB_REPOSITORY": "test/repo",
                "GITHUB_STEP_SUMMARY": f"{directory}/summary.md",
                "FAILURE": failure,
            },
        )
