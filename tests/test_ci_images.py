"""Image selection fails safe on the event's actual Git change set."""

import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from scripts import ci_images

ROOT = Path(__file__).resolve().parents[1]


class ImageWorkflowTest(unittest.TestCase):
    def test_only_quality_and_core_test_shards_select_the_workflow_linter(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        selected = {
            name: step
            for name, job in workflow["jobs"].items()
            for step in job.get("steps", [])
            if step.get("uses") == "$/.github/actions/setup"
            and "workflow-lint" in step.get("with", {})
        }
        setup = {"uses": "$/.github/actions/setup", "with": {"workflow-lint": "true"}}
        self.assertEqual(selected, {"quality": setup, "test": setup})

    def test_server_wheel_uses_the_backend_installed_by_project_setup(self):
        action = yaml.safe_load((ROOT / ".github/actions/image/action.yml").read_text())
        self.assertEqual(
            action["runs"]["steps"][:2],
            [
                {"uses": "$/.github/actions/setup"},
                {
                    "name": "Check dependency lock and build wheel",
                    "shell": "bash",
                    "run": (
                        "pdm run python -m scripts.container_lock check\n"
                        'export SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"\n'
                        "pdm build --no-sdist --no-isolation\n"
                    ),
                },
            ],
        )

    def test_server_scan_exports_a_clean_verdict_that_main_ci_records_for_release(self):
        action = yaml.safe_load((ROOT / ".github/actions/image/action.yml").read_text())
        self.assertEqual(
            action["outputs"].get("advisories"),
            {
                "description": "Validated High/Critical verdict (none or found)",
                "value": "${{ steps.scan.outputs.advisories }}",
            },
        )
        self.assertEqual(
            [step for step in action["runs"]["steps"] if step.get("id") == "scan"],
            [
                {
                    "name": "Enforce zero High and Critical",
                    "id": "scan",
                    "shell": "bash",
                    "env": {"ENFORCE": "${{ inputs.enforce }}"},
                    "run": "pdm run python scripts/image_scan.py tmp/image/scan.json "
                    '--enforce "$ENFORCE" --output-advisories',
                }
            ],
        )
        ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        self.assertEqual(
            [
                step
                for step in ci["jobs"]["image"]["steps"]
                if step.get("name") == "Record clean server image scan for Release"
            ],
            [
                {
                    "name": "Record clean server image scan for Release",
                    "if": "steps.server-image.outputs.advisories == 'none'",
                    "run": 'echo "The server image scan is clean."',
                }
            ],
        )

    def test_scanner_consumers_keep_exact_commands_and_read_one_full_image_pin(self):
        pin = (ROOT / "container/trivy-image.txt").read_text()
        self.assertIsNotNone(
            re.fullmatch(r"ghcr\.io/aquasecurity/trivy@sha256:[a-f0-9]{64}\n", pin)
        )
        action = yaml.safe_load((ROOT / ".github/actions/image/action.yml").read_text())
        scan = [
            step
            for step in action["runs"]["steps"]
            if step.get("name") == "Produce complete vulnerability report and SBOM"
        ]
        self.assertEqual(
            scan,
            [
                {
                    "name": "Produce complete vulnerability report and SBOM",
                    "shell": "bash",
                    "run": 'trivy="$(cat container/trivy-image.txt)"\n'
                    'docker run --rm -v "$PWD/tmp/image:/evidence" '
                    '-v nci-si-trivy-cache:/root/.cache/trivy "$trivy" image '
                    "--input /evidence/image.tar --scanners vuln --format json "
                    "--output /evidence/scan.json\n"
                    'docker run --rm -v "$PWD/tmp/image:/evidence" '
                    '-v nci-si-trivy-cache:/root/.cache/trivy "$trivy" image '
                    "--input /evidence/image.tar --format cyclonedx "
                    "--output /evidence/sbom.cdx.json\n",
                }
            ],
        )
        ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        companions = [
            step
            for step in ci["jobs"]["companions"]["steps"]
            if step.get("name") == "Scan every companion and retain SBOMs"
        ]
        self.assertEqual(
            companions,
            [
                {
                    "name": "Scan every companion and retain SBOMs",
                    "env": {"ENFORCE": "${{ needs.changes.outputs.dependencies != 'false' }}"},
                    "run": "mkdir -p tmp/companion-security\n"
                    'trivy="$(cat container/trivy-image.txt)"\n'
                    "for image in docs admin; do\n"
                    '  docker save --output "tmp/companion-security/$image.tar" '
                    '"nci-si-$image:local"\n'
                    '  docker run --rm -v "$PWD/tmp/companion-security:/evidence" '
                    '-v nci-si-trivy-cache:/root/.cache/trivy "$trivy" image '
                    '--input "/evidence/$image.tar" --scanners vuln --format json '
                    '--output "/evidence/$image-scan.json"\n'
                    '  docker run --rm -v "$PWD/tmp/companion-security:/evidence" '
                    '-v nci-si-trivy-cache:/root/.cache/trivy "$trivy" image '
                    '--input "/evidence/$image.tar" --format cyclonedx '
                    '--output "/evidence/$image-sbom.cdx.json"\n'
                    "done\n"
                    "pdm run python scripts/image_scan.py tmp/companion-security/docs-scan.json "
                    '--enforce "$ENFORCE"\n'
                    "pdm run python scripts/image_scan.py tmp/companion-security/admin-scan.json "
                    '--enforce "$ENFORCE"\n',
                }
            ],
        )

    def test_selection_publishes_one_dependency_flag_alongside_existing_image_decisions(self):
        jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"]
        self.assertEqual(
            jobs["changes"]["outputs"],
            {
                "image": "${{ steps.select.outputs.image }}",
                "companions": "${{ steps.select.outputs.companions }}",
                "dependencies": "${{ steps.select.outputs.dependencies }}",
                "aws": "${{ steps.select.outputs.aws }}",
                "aws_test": "${{ steps.select.outputs.aws_test }}",
            },
        )

    def test_selector_installs_its_python_runtime_before_executing(self):
        jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"]
        steps = jobs["changes"]["steps"]
        setup = [step for step in steps if "setup-python@" in step.get("uses", "")]
        self.assertEqual(len(setup), 1, "The selector requires Python 3.14, not runner Python")
        self.assertEqual(setup[0]["with"]["python-version"], "3.14")
        command = next(step for step in steps if step.get("id") == "select")
        self.assertLess(steps.index(setup[0]), steps.index(command))

    def test_same_named_image_jobs_use_event_sha_selection_and_main_always_runs(self):
        jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"]
        self.assertIn("changes", jobs, "PR images need fail-safe change selection")
        selector = jobs["changes"]
        checkout = next(
            step
            for step in selector["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        )
        self.assertEqual(checkout["with"]["fetch-depth"], 0)
        step = next(step for step in selector["steps"] if step.get("id") == "select")
        self.assertEqual(step["id"], "select")
        self.assertEqual(
            step["run"],
            'python3 -m scripts.ci_images "$EVENT_NAME" "$BASE_SHA" "$HEAD_SHA" '
            '>> "$GITHUB_OUTPUT"',
        )
        self.assertEqual(
            step["env"],
            {
                "EVENT_NAME": "${{ github.event_name }}",
                "BASE_SHA": "${{ github.event.pull_request.base.sha || github.event.before }}",
                "HEAD_SHA": "${{ github.event.pull_request.head.sha || github.sha }}",
            },
        )
        self.assertEqual(jobs["image"]["needs"], ["changes"])
        self.assertEqual(
            jobs["image"]["if"],
            "github.event_name != 'pull_request' || needs.changes.outputs.image == 'true'",
        )
        for job, name in (
            ("image", "container (amd64)"),
            ("companions", "companion containers (amd64)"),
        ):
            self.assertEqual(jobs[job]["name"], name)
            self.assertEqual(selector["outputs"][job], "${{ steps.select.outputs." + job + " }}")


class ImageSelectionTest(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Test role")
        self.git("config", "user.email", "test@example.invalid")
        self.commit("initial.txt")

    def git(self, *arguments):
        return subprocess.check_output(  # noqa: S603 - fixed Git operations in the owned repository
            [shutil.which("git"), *arguments], cwd=self.root, text=True, stderr=subprocess.PIPE
        ).strip()

    def commit(self, path):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("changed\n")
        self.git("add", "--", path)
        self.git("commit", "-m", "test: change input")
        return self.git("rev-parse", "HEAD")

    def selected(self, base, head, event="pull_request"):
        result = subprocess.run(  # noqa: S603 - real local entry point, fixed arguments, no shell
            [sys.executable, "-P", "-m", "scripts.ci_images", event, base, head],
            cwd=self.root,
            env=os.environ | {"PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        decisions = dict(line.split("=", 1) for line in result.stdout.splitlines())
        return decisions, result

    def assert_selection(
        self,
        base,
        head,
        image,
        companions,
        event="pull_request",
        dependencies="false",
        code=0,
        aws="false",
        aws_test=None,
    ):
        decisions, result = self.selected(base, head, event)
        self.assertEqual(
            decisions,
            {
                "image": image,
                "companions": companions,
                "dependencies": dependencies,
                "aws": aws,
                "aws_test": aws if aws_test is None else aws_test,
            },
            result.stderr,
        )
        self.assertEqual(result.returncode, code, result.stderr)

    def test_dependency_flag_matches_only_the_four_approved_path_families(self):
        paths = (
            "pyproject.toml",
            "pdm.lock",
            "acceptance/pyproject.toml",
            "container/requirements-amd64.txt",
            "container/companion-requirements.txt",
            "container/pdm-bootstrap-requirements.txt",
            "src/nci_sip_mcp/server-requirements.txt",
            "docs/site-assets/package.json",
            "docs/site-assets/package-lock.json",
            "Dockerfile",
            "Dockerfile.new",
            "New.Dockerfile",
            "nested/Dockerfile",
            "nested/Dockerfile.new",
            "nested/deeper/New.Dockerfile",
        )
        for path in paths:
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                head = self.commit(path)
                self.assert_selection(base, head, "true", "true", dependencies="true")

    def test_aws_dependency_changes_select_aws_audit_not_server_enforcement(self):
        base = self.git("rev-parse", "HEAD")
        self.commit("infra/aws/pyproject.toml")
        head = self.commit("infra/aws/pdm.lock")
        self.assert_selection(base, head, "false", "false", aws="true")

    def test_server_code_selects_template_checks_without_an_aws_audit(self):
        for path in ("src/nci_sip_mcp/config.py", "src/nci_sip_mcp/validation.py"):
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                head = self.commit(path)
                self.assert_selection(base, head, "true", "true", aws_test="true")

    def test_aws_code_changes_select_their_own_checks(self):
        base = self.git("rev-parse", "HEAD")
        head = self.commit("infra/aws/tests/check.py")
        self.assert_selection(base, head, "false", "false", aws="true")
        mixed = self.commit("infra/aws-other/entry.py")
        self.assert_selection(head, mixed, "true", "true")
        self.assert_selection(base, mixed, "true", "true", aws="true")
        self.assert_selection(base, head, "true", "true", "push", aws="true")
        self.git("rm", "infra/aws/tests/check.py")
        self.git("commit", "-m", "test: delete AWS input")
        self.assert_selection(mixed, self.git("rev-parse", "HEAD"), "false", "false", aws="true")

    def test_renaming_a_dependency_input_out_of_the_family_still_enforces_findings(self):
        base = self.commit("pdm.lock")
        (self.root / "tests").mkdir()
        self.git("mv", "pdm.lock", "tests/old-lock.txt")
        self.git("commit", "-m", "test: rename dependency input")
        self.assert_selection(
            base, self.git("rev-parse", "HEAD"), "true", "true", dependencies="true"
        )

    def test_deleting_a_dependency_input_still_enforces_findings(self):
        base = self.commit("pdm.lock")
        self.git("rm", "pdm.lock")
        self.git("commit", "-m", "test: remove dependency input")
        self.assert_selection(
            base, self.git("rev-parse", "HEAD"), "true", "true", dependencies="true"
        )

    def test_unknown_inputs_select_both_and_only_known_noninputs_skip(self):
        cases = (
            ("new_runtime/input.bin", "true", "true"),
            ("tests/test_new.py", "false", "false"),
            ("acceptance/selftests/test_new.py", "false", "true"),
            (".github/ISSUE_TEMPLATE/new.yml", "false", "false"),
            (".github/PULL_REQUEST_TEMPLATE.md", "false", "false"),
            (".github/PULL_REQUEST_TEMPLATE/other.md", "false", "false"),
            ("acceptance/src/x.py", "true", "true"),
            ("docs/site-assets/x.js", "true", "true"),
            ("AGENTS.md", "false", "true"),
            ("README.md", "true", "true"),
            ("QUICKSTART.md", "false", "true"),
            ("CONTRIBUTING.md", "false", "true"),
            ("ARCHITECTURE.md", "false", "true"),
            ("docs/new-guide.md", "false", "true"),
            ("src/new_package/README.md", "true", "true"),
            ("scripts/ci_images.py", "true", "true"),
            (".github/workflows/ci.yml", "true", "true"),
            (".github/actions/new/action.yml", "true", "true"),
            ("nested/pyproject.toml", "true", "true"),
            ("nested/package-lock.json", "true", "true"),
            ("pdm.lock.bak", "true", "true"),
            ("scripts/requirements.txt", "true", "true"),
        )
        for path, image, companions in cases:
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                head = self.commit(path)
                self.assert_selection(base, head, image, companions)

    def test_tracked_pull_request_template_skips_images_but_a_lookalike_does_not(self):
        for path, selected in (
            (".github/pull_request_template.md", "false"),
            (".github/pull_request_template.py", "true"),
        ):
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                head = self.commit(path)
                self.assert_selection(base, head, selected, selected)

    def test_whole_event_range_not_only_last_commit_selects_inputs(self):
        base = self.git("rev-parse", "HEAD")
        self.commit("new_runtime/input.bin")
        head = self.commit("tests/test_later.py")
        self.assert_selection(base, head, "true", "true")

    def test_base_only_changes_are_not_part_of_the_pull_request(self):
        self.git("checkout", "-b", "topic")
        head = self.commit("tests/topic.py")
        self.git("checkout", "main")
        base = self.commit("runtime.py")
        self.assert_selection(base, head, "false", "false")

    def test_non_full_sha_inputs_fail_safe_without_creating_output_files(self):
        base = self.git("rev-parse", "HEAD")
        middle = self.commit("tests/middle.py")
        head = self.commit("tests/head.py")
        self.git("branch", middle + "x", middle)
        for invalid in ("HEAD~1", middle[:7], middle + "x", "--output=selector-output"):
            for start, end in ((invalid, head), (base, invalid)):
                with self.subTest(base=start, head=end):
                    before = set(self.root.iterdir())
                    self.assert_selection(
                        start, end, "true", "true", dependencies="true", code=1, aws="true"
                    )
                    self.assertEqual(set(self.root.iterdir()), before)

    def test_renames_count_both_paths_and_deletions_still_select(self):
        base = self.commit("runtime.bin")
        (self.root / "tests").mkdir()
        self.git("mv", "runtime.bin", "tests/moved.bin")
        self.git("commit", "-m", "test: move runtime into ignored path")
        head = self.git("rev-parse", "HEAD")
        self.assert_selection(base, head, "true", "true")
        base = self.commit("another-runtime.bin")
        self.git("rm", "another-runtime.bin")
        self.git("commit", "-m", "test: remove runtime")
        self.assert_selection(base, self.git("rev-parse", "HEAD"), "true", "true")

    def test_push_and_schedule_classify_the_producing_range_and_still_build_both_images(self):
        base = self.git("rev-parse", "HEAD")
        changed = self.commit("container/Admin.Dockerfile")
        head = self.commit("tests/test_only.py")
        for event, start, end, dependencies in (
            ("push", base, head, "true"),
            ("push", changed, head, "false"),
            ("schedule", "", changed, "true"),
            ("schedule", "", head, "false"),
            ("workflow_dispatch", "", head, "true"),
        ):
            with self.subTest(event=event, start=start, end=end):
                self.assert_selection(
                    start,
                    end,
                    "true",
                    "true",
                    event,
                    dependencies=dependencies,
                    aws="true" if event == "workflow_dispatch" else "false",
                )

    def test_empty_or_unavailable_diff_keeps_checks_visible_and_fails_closed(self):
        root = self.git("rev-parse", "HEAD")
        head = self.commit("tests/test_only.py")
        for event, start, end, dependencies, code in (
            ("pull_request", head, head, "false", 0),
            ("pull_request", "0" * 40, head, "true", 1),
            ("pull_request", root, "0" * 40, "true", 1),
            ("push", "0" * 40, head, "true", 1),
            ("schedule", "", root, "true", 1),
            ("schedule", "", "HEAD", "true", 1),
        ):
            with self.subTest(event=event, base=start, head=end):
                self.assert_selection(
                    start,
                    end,
                    "true",
                    "true",
                    event,
                    dependencies=dependencies,
                    code=code,
                    aws="true" if code else "false",
                )


class ChangePathFailureTest(unittest.TestCase):
    def test_unterminated_git_output_cannot_hide_a_dependency_change(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            git = root / "git"
            git.write_text(
                f"#!{sys.executable}\nimport sys\n"
                "assert sys.argv[1:4] == ['diff', '--name-only', '--no-renames']\n"
                "sys.stdout.buffer.write(b'tests/only.py\\0pdm.loc')\n"
            )
            git.chmod(0o755)
            result = subprocess.run(  # noqa: S603 - real selector and fixed Git-output boundary
                [sys.executable, "-m", "scripts.ci_images", "pull_request", "a" * 40, "b" * 40],
                cwd=ROOT,
                env=os.environ | {"PATH": directory + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(
                dict(line.split("=", 1) for line in result.stdout.splitlines()),
                {
                    "image": "true",
                    "companions": "true",
                    "dependencies": "true",
                    "aws": "true",
                    "aws_test": "true",
                },
            )
            self.assertIn("evidence is unavailable", result.stderr)

    def test_git_timeout_reports_no_trustworthy_change_set(self):
        with patch.object(
            ci_images.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 30)
        ):
            self.assertIsNone(ci_images.changed_paths("a" * 40, "b" * 40))
