"""Local hooks and CI run the exact gates assigned to their boundaries."""

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from fakes import workflow_yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / ".pre-commit-config.yaml"
CI = ROOT / ".github" / "workflows" / "ci.yml"


def configuration():
    return yaml.safe_load(CONFIG.read_text())


def install_hooks(repository, environment=None):
    environment = environment or os.environ
    clean = {name: value for name, value in environment.items() if not name.startswith("GIT_")}
    clean.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(
        ["git", "init", "--quiet", "--template="],  # noqa: S607 - Git is the developer boundary.
        cwd=repository,
        env=clean,
        check=True,
    )
    subprocess.run(  # noqa: S603 - all arguments are fixed or repository-owned paths.
        [sys.executable, "-m", "pre_commit", "install", "--config", str(CONFIG)],
        cwd=repository,
        env=clean,
        check=True,
        capture_output=True,
        text=True,
    )


class CommitHookTest(unittest.TestCase):
    def test_external_hook_revisions_keep_full_version_tags_and_agree_by_repository(self):
        revisions = {}
        for repository in configuration()["repos"]:
            if repository["repo"] == "local":
                continue
            revision = repository["rev"]
            self.assertIsNotNone(re.fullmatch(r"v[0-9]+(?:\.[0-9]+){2}", revision))
            self.assertEqual(revisions.setdefault(repository["repo"], revision), revision)
        self.assertEqual(
            set(revisions),
            {
                "https://github.com/pre-commit/pre-commit-hooks",
                "https://github.com/gitleaks/gitleaks",
                "https://github.com/zizmorcore/zizmor-pre-commit",
            },
        )

    def test_only_the_commit_stage_is_installed_and_run_by_default(self):
        config = configuration()
        self.assertEqual(config["default_install_hook_types"], ["pre-commit"])
        self.assertEqual(config["default_stages"], ["pre-commit"])
        self.assertEqual(config["exclude"], "^tmp/")

    def test_external_hooks_keep_their_commit_stage_and_arguments(self):
        external = {}
        for repository in configuration()["repos"]:
            if repository["repo"] != "local":
                external.setdefault(repository["repo"], []).extend(repository["hooks"])

        commit = {"stages": ["pre-commit"]}
        self.assertEqual(
            external,
            {
                "https://github.com/pre-commit/pre-commit-hooks": [
                    commit
                    | {
                        "id": "trailing-whitespace",
                        "args": ["--markdown-linebreak-ext=md"],
                        "exclude": r"^docs/site-assets/fonts/.*-OFL\.txt$",
                    },
                    commit | {"id": "end-of-file-fixer"},
                    commit | {"id": "mixed-line-ending", "args": ["--fix=lf"]},
                    commit | {"id": "check-json"},
                    commit | {"id": "check-yaml"},
                    commit | {"id": "check-toml"},
                    commit | {"id": "check-ast"},
                    commit | {"id": "check-merge-conflict"},
                    commit | {"id": "check-case-conflict"},
                    commit | {"id": "debug-statements"},
                    commit | {"id": "check-builtin-literals"},
                    commit | {"id": "check-docstring-first"},
                    commit | {"id": "check-symlinks"},
                    commit | {"id": "destroyed-symlinks"},
                    commit | {"id": "detect-private-key"},
                    commit
                    | {
                        "id": "check-added-large-files",
                        "args": ["--maxkb=1000"],
                        "exclude": r"^pdm\.lock$",
                    },
                    commit
                    | {
                        "id": "name-tests-test",
                        "args": ["--pytest-test-first"],
                        "exclude": r"^tests/fakes\.py$",
                    },
                ],
                "https://github.com/gitleaks/gitleaks": [commit | {"id": "gitleaks"}],
                "https://github.com/zizmorcore/zizmor-pre-commit": [
                    commit | {"id": "zizmor", "args": ["--offline"]},
                ],
            },
        )

    def test_local_hooks_keep_their_exact_commit_stage_configuration(self):
        local = [
            hook
            for repo in configuration()["repos"]
            if repo["repo"] == "local"
            for hook in repo["hooks"]
        ]
        common = {"language": "system", "stages": ["pre-commit"]}
        self.assertEqual(
            local,
            [
                common
                | {
                    "id": "actionlint",
                    "name": "actionlint",
                    "entry": "pdm run actionlint",
                    "files": r"^\.github/(workflows/.*\.ya?ml|actionlint\.yaml)$",
                    "pass_filenames": False,
                },
                common
                | {
                    "id": "ruff-format",
                    "name": "ruff format",
                    "entry": "pdm run ruff format --no-cache --force-exclude",
                    "types_or": ["python", "pyi"],
                },
                common
                | {
                    "id": "ruff-check",
                    "name": "ruff check",
                    "entry": "pdm run ruff check --no-cache --fix "
                    "--exit-non-zero-on-fix --force-exclude",
                    "types_or": ["python", "pyi"],
                },
                common
                | {
                    "id": "runtime-imports",
                    "name": "Ruff runtime import boundary",
                    "entry": "pdm run runtime-imports",
                    "files": r"^(ruff-runtime\.toml|pyproject\.toml|(?:src|scripts)/.*\.pyi?)$",
                    "pass_filenames": False,
                },
                common
                | {
                    "id": "basedpyright",
                    "name": "basedpyright",
                    "entry": "pdm run basedpyright",
                    "pass_filenames": False,
                    "always_run": True,
                },
                common
                | {
                    "id": "upstream-requirements",
                    "name": "upstream requirements packages are current",
                    "entry": "pdm run python scripts/upstream_requirements.py --check",
                    "pass_filenames": False,
                    "always_run": True,
                },
                common
                | {
                    "id": "installer-requirements",
                    "name": "installer requirements are current",
                    "entry": "pdm export -G server -G build "
                    "-o src/nci_sip_mcp/server-requirements.txt",
                    "pass_filenames": False,
                    "files": r"^(pyproject\.toml|pdm\.lock|"
                    r"src/nci_sip_mcp/server-requirements\.txt)$",
                },
                common
                | {
                    "id": "complexity",
                    "name": "cyclomatic complexity below 8",
                    "entry": "pdm run python scripts/validation/check_complexity.py",
                    "types": ["python"],
                    "pass_filenames": False,
                },
                common
                | {
                    "id": "test-quality",
                    "name": "tests that can catch a regression",
                    "entry": "pdm run python scripts/validation/check_test_quality.py",
                    "files": r"^(?:(?:tests|test_support|acceptance/(?:tests|selftests))/.*\.py"
                    r"|scripts/container_smoke\.py)$",
                },
                common
                | {
                    "id": "test-ratchets",
                    "name": "import and typing ratchets",
                    "entry": "pdm run pytest -q tests/test_test_module_imports.py "
                    "tests/test_typing_conventions.py",
                    "pass_filenames": False,
                    "always_run": True,
                },
                common
                | {
                    "id": "dead-code",
                    "name": "dead code",
                    "entry": "pdm run vulture",
                    "types": ["python"],
                    "pass_filenames": False,
                },
            ],
        )

    def test_real_install_creates_only_the_commit_hook(self):
        with TemporaryDirectory() as directory:
            repository = Path(directory)
            install_hooks(repository)
            installed = sorted(path.name for path in (repository / ".git" / "hooks").iterdir())

        self.assertEqual(installed, ["pre-commit"])

    def test_real_install_cannot_modify_an_inherited_git_directory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            decoy = root / "decoy"
            target = root / "target"
            decoy.mkdir()
            target.mkdir()
            install_hooks(decoy)
            config = decoy / ".git" / "config"
            hooks = decoy / ".git" / "hooks"
            before = config.read_bytes(), sorted(path.name for path in hooks.iterdir())
            poisoned = os.environ | {"GIT_DIR": str(decoy / ".git")}

            install_hooks(target, poisoned)

            self.assertEqual(
                (config.read_bytes(), sorted(path.name for path in hooks.iterdir())), before
            )


class PullRequestCheckTest(unittest.TestCase):
    def test_ci_runs_hooks_and_http_fixtures_independently_of_aws(self):
        workflow = yaml.safe_load(CI.read_text())
        http_step = "Run every applicable remote fixture case and report required skips"
        for job, expected in (
            (
                "quality",
                [
                    {"run": "pdm run pre-commit run --all-files --show-diff-on-failure"},
                ],
            ),
            (
                "acceptance-http",
                [{"name": http_step, "run": "pdm run acceptance-http"}],
            ),
        ):
            with self.subTest(job=job):
                configured = workflow["jobs"][job]
                self.assertIsNone(configured.get("if"))
                self.assertIsNone(configured.get("continue-on-error"))
                self.assertEqual([step for step in configured["steps"] if "run" in step], expected)

    def test_selected_aws_checks_run_on_pr_and_dispatch_outside_main_release_ci(self):
        jobs = workflow_yaml(CI.read_text())["jobs"]
        self.assertEqual(
            jobs.get("aws-audit"),
            {
                "needs": ["changes"],
                "if": "github.event_name != 'push' && needs.changes.outputs.aws != 'false'",
                "uses": "$/.github/workflows/aws-audit.yml",
            },
        )
        self.assertEqual(
            jobs.get("aws-test"),
            {
                "needs": ["changes"],
                "if": "github.event_name != 'push' && needs.changes.outputs.aws_test != 'false'",
                "name": "AWS offline tests",
                "runs-on": "ubuntu-24.04",
                "timeout-minutes": 10,
                "steps": [
                    {"uses": "actions/checkout@PIN", "with": {"persist-credentials": False}},
                    {"uses": "$/.github/actions/setup", "with": {"bootstrap-only": "true"}},
                    {
                        "uses": "actions/setup-node@PIN",
                        "with": {"node-version": "24", "package-manager-cache": False},
                    },
                    {
                        "uses": "actions/cache@PIN",
                        "with": {
                            "path": "~/.cache/pdm",
                            "key": (
                                "pdm-aws-${{ runner.os }}-${{ runner.arch }}-"
                                "${{ hashFiles('infra/aws/pdm.lock') }}"
                            ),
                        },
                    },
                    {
                        "name": "Check the independent AWS project offline",
                        "working-directory": "infra/aws",
                        "env": {"PDM_IGNORE_ACTIVE_VENV": "1", "AWS_EC2_METADATA_DISABLED": "true"},
                        "run": "pdm lock --check\npdm sync -G test\npdm run test\n",
                    },
                ],
            },
        )
