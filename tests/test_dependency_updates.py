"""Dependency selection and update automation cover every committed ecosystem."""

import re
import subprocess
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from advisory_contract import ENFORCE, captured, reporter

from fakes import workflow_yaml

ROOT = Path(__file__).resolve().parents[1]


def read_yaml(name):
    return workflow_yaml((ROOT / name).read_text(encoding="utf-8"))


def tracked(pattern):
    result = subprocess.run(  # noqa: S603 - Git lists this repository's tracked manifests.
        ["git", "ls-files", pattern],  # noqa: S607 - Git is the repository boundary.
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [ROOT / name for name in result.stdout.splitlines()]


def compose_manifests(root=ROOT):
    patterns = ("**/*compose*.yaml", "**/*compose*.yml")
    ignored = {".git", ".venv", "tmp"}
    return {
        path
        for pattern in patterns
        for path in root.glob(pattern)
        if not ignored.intersection(path.relative_to(root).parts)
    }


def registry_images(path):
    compose = yaml.safe_load(path.read_text(encoding="utf-8"))
    images = {
        service["image"] for service in compose.get("services", {}).values() if "image" in service
    }
    local = {"nci-si-admin:local", "nci-si-docs:local", "nci-sip-mcp:verified"}
    return images - local


class DependencyLockPolicyTest(unittest.TestCase):
    def test_workflow_lint_selects_only_the_hash_locked_wrapper(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        lock = tomllib.loads((ROOT / "pdm.lock").read_text())
        groups = project["dependency-groups"]
        wrappers = [package for package in lock["package"] if "workflow-lint" in package["groups"]]
        self.assertEqual(
            [(item["name"], item["groups"]) for item in wrappers],
            [("actionlint-py", ["workflow-lint"])],
        )
        (wrapper,) = wrappers
        self.assertRegex(wrapper["version"], r"^[0-9]+(?:\.[0-9]+){3}$")
        self.assertEqual(groups["workflow-lint"], [f"actionlint-py=={wrapper['version']}"])
        (archive,) = wrapper["files"]
        self.assertEqual(archive["file"], f"actionlint_py-{wrapper['version']}.tar.gz")
        self.assertRegex(archive["hash"], r"^sha256:[0-9a-f]{64}$")

    def test_workflow_linter_backend_inputs_are_pinned_in_lint(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        lock = tomllib.loads((ROOT / "pdm.lock").read_text())
        names = {"setuptools", "wheel", "requests", "semver"}
        backend = {
            item.split("==")[0]: item
            for item in project["dependency-groups"]["lint"]
            if item.split("==")[0] in names
        }
        self.assertEqual(set(backend), names)
        locked = {
            item["name"]: item["version"] for item in lock["package"] if "lint" in item["groups"]
        }
        for name, requirement in backend.items():
            self.assertRegex(requirement, rf"^{re.escape(name)}==[0-9]+(?:\.[0-9]+)+$")
            self.assertEqual(requirement, f"{name}=={locked[name]}")

    def test_native_lock_keeps_all_groups_without_a_script_alias(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        scripts = project["tool"]["pdm"]["scripts"]

        self.assertEqual(
            project["tool"]["pdm"]["options"],
            {
                "install": ["-G", "server", "-G", "index"],
                "sync": ["-G", "server", "-G", "index"],
                "lock": ["-G", ":all"],
            },
        )
        self.assertIsNone(scripts.get("lock"))


class DependencyAuditWorkflowTest(unittest.TestCase):
    def test_dependency_licence_checks_graph_additions_without_vulnerability_or_write_authority(
        self,
    ):
        workflow = read_yaml(".github/workflows/audit.yml")
        self.assertEqual(
            workflow["jobs"].get("dependency-licence"),
            {
                "name": "dependency licence",
                "if": "github.event_name == 'pull_request'",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 10,
                "permissions": {"contents": "read"},
                "steps": [
                    {
                        "uses": "actions/checkout@PIN",
                        "with": {
                            "fetch-depth": 0,
                            "persist-credentials": False,
                        },
                    },
                    {
                        "uses": "actions/setup-python@PIN",
                        "with": {"python-version": "3.14"},
                    },
                    {
                        "uses": "actions/dependency-review-action@PIN",
                        "id": "licences",
                        "with": {
                            "vulnerability-check": False,
                            "license-check": True,
                            "fail-on-scopes": "runtime, development, unknown",
                            "allow-licenses": (
                                "MIT, MIT-0, Apache-2.0, BSD-2-Clause, BSD-2-Clause-Views, "
                                "BSD-3-Clause, 0BSD, ISC, PSF-2.0, Python-2.0, Python-2.0.1, "
                                "MPL-2.0, Unlicense, Zlib, CC0-1.0, CNRI-Python"
                            ),
                            "allow-dependencies-licenses": "pkg:npm/elkjs",
                        },
                    },
                    {
                        "name": "Report reviewed graph changes and require detected licences",
                        "if": "${{ !cancelled() }}",
                        "env": {
                            "BASE": "${{ github.event.pull_request.base.sha }}",
                            "HEAD": "${{ github.event.pull_request.head.sha }}",
                            "CHANGES": "${{ steps.licences.outputs.dependency-changes }}",
                            "INVALID": "${{ steps.licences.outputs.invalid-license-changes }}",
                            "GH_TOKEN": "${{ github.token }}",
                        },
                        "run": "python3 -m scripts.dependency_licence",
                    },
                ],
            },
        )

    def test_npm_audit_is_a_separate_visible_failure_without_required_authority(self) -> None:
        workflow = read_yaml(".github/workflows/audit.yml")
        self.assertEqual(
            workflow["jobs"].get("npm-audit"),
            {
                "name": "npm audit",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 5,
                "permissions": {"contents": "read"},
                "needs": ["changes"],
                "if": "${{ !cancelled() }}",
                "steps": [
                    {
                        "uses": "actions/checkout@PIN",
                        "with": {"persist-credentials": False},
                    },
                    {
                        "uses": "actions/setup-node@PIN",
                        "with": {"node-version": "24", "package-manager-cache": False},
                    },
                    {
                        "uses": "actions/setup-python@PIN",
                        "with": {"python-version": "3.14"},
                    },
                    {"run": "npm ci --prefix docs/site-assets --ignore-scripts"},
                    {
                        "name": "Audit documentation dependencies",
                        "id": "audit",
                        "continue-on-error": True,
                        "run": captured(
                            "npm audit --prefix docs/site-assets --audit-level high",
                            "npm-audit.json",
                            "--json",
                        ),
                    },
                    {
                        "name": "Report the npm audit verdict",
                        "if": "${{ !cancelled() }}",
                        "env": {
                            "AUDIT_EXIT": "${{ steps.audit.outputs.exit_code }}",
                            "ENFORCE": ENFORCE,
                        },
                        "run": (
                            'python3 -m scripts.advisory_gate npm "$RUNNER_TEMP/npm-audit.json" '
                            '--exit-code "$AUDIT_EXIT" --enforce "$ENFORCE"'
                        ),
                    },
                ],
            },
        )

    def test_audit_checks_age_then_vulnerabilities(self):
        workflow = read_yaml(".github/workflows/audit.yml")
        self.assertEqual(
            workflow[True],
            {
                "workflow_dispatch": None,
                "pull_request": None,
                "push": {"branches": ["main"]},
                "schedule": [{"cron": "17 6 * * 1"}],
            },
        )
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(
            workflow["concurrency"],
            {
                "group": (
                    "audit-${{ github.event_name == 'pull_request' && github.ref || github.sha }}"
                ),
                "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
            },
        )
        job = workflow["jobs"]["pip-audit"]
        self.assertEqual(
            {key: value for key, value in job.items() if key != "steps"},
            {
                "name": "pip-audit",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 10,
                "needs": ["changes"],
                "if": "${{ !cancelled() }}",
            },
        )
        self.assertEqual(
            job["steps"],
            [
                {
                    "uses": "actions/checkout@PIN",
                    "with": {"fetch-depth": 0, "persist-credentials": False},
                },
                {"uses": "$/.github/actions/setup"},
                {
                    "name": "Reject dependencies released inside five days",
                    "run": "pdm run python -m scripts.dependency_age",
                },
                {
                    "name": "Verify the reviewed terminology index pin",
                    "env": {"GH_TOKEN": "${{ github.token }}"},
                    "run": "pdm run python -m scripts.terminology_audit verify-upstream",
                },
                {
                    "name": "Audit every locked dependency group",
                    "id": "project",
                    "if": "${{ !cancelled() }}",
                    "continue-on-error": True,
                    "run": (
                        "pdm export -G :all --without-hashes --no-extras "
                        '-o "$RUNNER_TEMP/all-requirements.txt"\n'
                        "pdm run python -m scripts.terminology_audit prepare-export "
                        '"$RUNNER_TEMP/all-requirements.txt" "$RUNNER_TEMP/requirements.txt"\n'
                        + captured(
                            'pdm run pip-audit -r "$RUNNER_TEMP/requirements.txt" '
                            "--no-deps --disable-pip --strict",
                            "project-audit.json",
                        )
                    ),
                },
                {
                    "name": "Audit the actual PDM tool environment",
                    "id": "bootstrap",
                    "if": "${{ !cancelled() }}",
                    "continue-on-error": True,
                    "env": {"PDM_TOOL_HOME": "${{ runner.temp }}/pdm-tool"},
                    "run": (
                        'tool_site="$("$PDM_TOOL_HOME/venv/bin/python" -c '
                        '\'import sysconfig; print(sysconfig.get_path("purelib"))\')"\n'
                        + captured(
                            'pdm run pip-audit --path "$tool_site" --strict', "bootstrap-audit.json"
                        )
                    ),
                },
                {
                    "name": "Report project audit verdict",
                    "id": "project-verdict",
                    "if": "${{ !cancelled() }}",
                    "env": {
                        "AUDIT_EXIT": "${{ steps.project.outputs.exit_code }}",
                        "ENFORCE": ENFORCE,
                    },
                    "run": reporter("pip", "project-audit.json"),
                },
                {
                    "name": "Report bootstrap audit verdict",
                    "id": "bootstrap-verdict",
                    "if": "${{ !cancelled() }}",
                    "env": {
                        "AUDIT_EXIT": "${{ steps.bootstrap.outputs.exit_code }}",
                        "ENFORCE": ENFORCE,
                    },
                    "run": reporter("pip", "bootstrap-audit.json"),
                },
                {
                    "name": "Record clean Python audit for Release",
                    "if": (
                        "${{ steps.project-verdict.outputs.advisories == 'none' && "
                        "steps.bootstrap-verdict.outputs.advisories == 'none' }}"
                    ),
                    "run": 'echo "Project and bootstrap Python audit reports are clean."',
                },
                {
                    "uses": "actions/upload-artifact@PIN",
                    "if": "${{ !cancelled() }}",
                    "with": {
                        "name": "python-audit-evidence",
                        "path": "${{ runner.temp }}/*-audit.json",
                        "if-no-files-found": "warn",
                        "retention-days": 30,
                    },
                },
            ],
        )

    def test_aws_audit_reports_on_aws_main_pushes_daily_and_for_selected_ci_runs(self):
        path = ".github/workflows/aws-audit.yml"
        self.assertTrue((ROOT / path).is_file(), "AWS needs an independent daily audit")
        workflow = read_yaml(path)
        self.assertEqual(
            workflow[True],
            {
                "workflow_call": None,
                "workflow_dispatch": None,
                "push": {"branches": ["main"], "paths": ["infra/aws/**"]},
                "schedule": [{"cron": "37 6 * * *"}],
            },
        )
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        job = workflow["jobs"]["aws-audit"]
        self.assertEqual(
            {key: value for key, value in job.items() if key != "steps"},
            {"name": "AWS lock audit", "runs-on": "ubuntu-24.04", "timeout-minutes": 10},
        )
        self.assertEqual(
            job["steps"],
            [
                {
                    "uses": "actions/checkout@PIN",
                    "with": {"fetch-depth": 0, "persist-credentials": False},
                },
                {"uses": "$/.github/actions/setup"},
                {
                    "name": "Check the independent AWS lock",
                    "run": "pdm lock -p infra/aws --check",
                },
                {
                    "name": "Reject AWS dependencies released inside five days",
                    "if": "${{ !cancelled() }}",
                    "run": "pdm run python -m scripts.dependency_age --aws",
                },
                {
                    "name": "Audit every AWS group separately from the server",
                    "id": "aws",
                    "if": "${{ !cancelled() }}",
                    "continue-on-error": True,
                    "run": (
                        "pdm export -p infra/aws -G :all --without-hashes --no-extras "
                        '-o "$RUNNER_TEMP/aws-export.txt"\n'
                        "pdm run python -m scripts.terminology_audit prepare-export "
                        '"$RUNNER_TEMP/aws-export.txt" "$RUNNER_TEMP/aws-requirements.txt"\n'
                        + captured(
                            'pdm run pip-audit -r "$RUNNER_TEMP/aws-requirements.txt" '
                            "--no-deps --disable-pip --strict",
                            "aws-audit.json",
                        )
                    ),
                },
                {
                    "name": "Report AWS audit verdict",
                    "if": "${{ !cancelled() }}",
                    "env": {
                        "AUDIT_EXIT": "${{ steps.aws.outputs.exit_code }}",
                        "ENFORCE": "true",
                    },
                    "run": reporter("pip", "aws-audit.json"),
                },
                {
                    "uses": "actions/upload-artifact@PIN",
                    "if": "${{ !cancelled() }}",
                    "with": {
                        "name": "aws-audit-evidence",
                        "path": "${{ runner.temp }}/aws-audit.json",
                        "if-no-files-found": "error",
                        "retention-days": 30,
                    },
                },
            ],
        )


class DependabotTest(unittest.TestCase):
    def test_new_compose_files_cannot_escape_registry_image_discovery(self):
        with TemporaryDirectory(prefix="tmp") as directory:
            root = Path(directory)
            root = root / "tmp"
            root.mkdir()
            manifest = root / "compose.new.yml"
            manifest.write_text("services:\n  app:\n    image: nci-si-other:latest\n")

            self.assertEqual(compose_manifests(root), {manifest})
            self.assertEqual(registry_images(manifest), {"nci-si-other:latest"})

    def entries(self):
        return read_yaml(".github/dependabot.yml")["updates"]

    def test_every_update_entry_has_the_exact_policy(self):
        expected = {
            ("github-actions", "/"): "actions",
            ("docker", "/"): "docker",
            ("docker", "/container"): "docker",
            ("npm", "/docs/site-assets"): "npm",
        }
        actual = {}
        for entry in self.entries():
            key = (entry["package-ecosystem"], entry["directory"])
            (group,) = entry["groups"]
            self.assertEqual(
                {k: entry[k] for k in ("schedule", "cooldown", "groups", "commit-message")},
                {
                    "schedule": {"interval": "weekly"},
                    "cooldown": {"default-days": 7},
                    "groups": {group: {"patterns": ["*"]}},
                    "commit-message": {"prefix": "ci"},
                },
            )
            actual[key] = group
        self.assertEqual(actual, expected)

    def test_every_dockerfile_directory_is_covered(self):
        entries = {(row["package-ecosystem"], row["directory"]) for row in self.entries()}
        docker_directories = {
            "/" + str(path.parent.relative_to(ROOT)).replace(".", "").strip("/")
            for path in tracked("*Dockerfile*")
        }
        docker_directories = {directory or "/" for directory in docker_directories}

        self.assertEqual(
            docker_directories,
            {directory for kind, directory in entries if kind == "docker"},
        )

    def test_every_npm_lock_directory_is_covered(self):
        entries = {(row["package-ecosystem"], row["directory"]) for row in self.entries()}
        npm_directories = {
            "/" + str(path.parent.relative_to(ROOT)) for path in tracked("*package-lock.json")
        }

        self.assertEqual(
            npm_directories,
            {directory for kind, directory in entries if kind == "npm"},
        )

    def test_every_compose_manifest_is_local_or_covered(self):
        entries = {(row["package-ecosystem"], row["directory"]) for row in self.entries()}
        manifests = compose_manifests()
        self.assertTrue(manifests)
        for path in manifests:
            with self.subTest(path=path.relative_to(ROOT)):
                images = registry_images(path)
                directory = "/" + str(path.parent.relative_to(ROOT))
                self.assertTrue(
                    not images or ("docker-compose", directory) in entries,
                    f"{path.relative_to(ROOT)} registry images: {sorted(images)}",
                )
