"""The runner owns the test paths, prepared fixture environment and engine configuration."""

import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from scripts.validation.mutmut_run import engine_config, engine_environment
from scripts.validation.mutmut_verdict import evidence_path


class MutmutRunTest(unittest.TestCase):
    def test_prepared_fixture_config_uses_its_project_and_leaves_timeout_to_mutmut(self):
        self.assertEqual(
            tomllib.loads(
                engine_config(
                    "fixture", ["src/pkg.py"], ["repo/acceptance/tests/test_case.py::test_case"]
                )
            ),
            {
                "tool": {
                    "mutmut": {
                        "source_paths": ["src"],
                        "only_mutate": ["src/pkg.py"],
                        "also_copy": ["repo"],
                        "use_git_change_detection": False,
                        "pytest_add_cli_args_test_selection": [
                            "repo/acceptance/tests/test_case.py::test_case"
                        ],
                        "pytest_add_cli_args": [
                            "-n",
                            "0",
                            "--no-cov",
                            "-p",
                            "scripts.validation.mutmut_pytest",
                            "--mutmut-test-cwd=repo/acceptance",
                            "-c",
                            "repo/acceptance/pyproject.toml",
                        ],
                    }
                },
            },
        )

    def test_both_target_and_peer_import_directories_exist_before_python_starts(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            env = engine_environment(project, "fixture")
            mutants = project / "mutants"
            paths = [mutants / name for name in ("src", "repo/src", "repo/acceptance/src", "repo")]
            tooling = Path(__file__).resolve().parents[1]
            self.assertEqual(env["PYTHONPATH"], os.pathsep.join(map(str, (*paths, tooling))))
            self.assertEqual([path.is_dir() for path in paths], [True, True, True, True])
            self.assertEqual(env["NCI_SIP_ACCEPTANCE_MODE"], "fixture")
            self.assertEqual(env["NCI_SIP_ACCEPTANCE_REGISTRY_RELEASE"], "required")

    def test_pytest_executes_in_the_source_checkout_but_retains_collection_node_paths(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        checkout = root / "repo"
        checkout.mkdir()
        (checkout / "test_checkout.py").write_text(
            "from pathlib import Path\n"
            "def test_cwd():\n    assert Path.cwd() == Path(__file__).parent\n"
        )
        tooling = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-v",
                "-p",
                "scripts.validation.mutmut_pytest",
                "--mutmut-test-cwd=repo",
                "--rootdir=.",
                "repo/test_checkout.py::test_cwd",
            ],
            cwd=root,
            env=os.environ | {"PYTHONPATH": str(tooling), "PYTEST_ADDOPTS": ""},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("repo/test_checkout.py::test_cwd PASSED", result.stdout)

    def test_pytest_evidence_distinguishes_completed_assertions_from_fixture_and_child_errors(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        output = scratch / "evidence"
        (scratch / "test_failure.py").write_text(
            "import pytest\n"
            "from httpx2 import ConnectError\n"
            "@pytest.fixture\n"
            "def broken():\n    raise AssertionError('fixture setup')\n"
            "@pytest.fixture\n"
            "def cleanup():\n    yield\n    raise RuntimeError('fixture teardown')\n"
            "def test_assertion():\n    assert False\n"
            "def test_connection():\n"
            "    raise ExceptionGroup('child', [ConnectError('Connection refused')])\n"
            "def test_wrapped():\n"
            "    try:\n        raise ConnectError('Connection refused')\n"
            "    except ConnectError as error:\n        raise AssertionError('child') from error\n"
            "def test_setup(broken):\n    assert True\n"
            "def test_teardown(cleanup):\n    assert False\n"
        )
        tooling = Path(__file__).resolve().parents[1]
        cases = (
            ("assertion", [{"phase": "call", "kind": "assertion"}], True),
            ("connection", [{"phase": "call", "kind": "builtins.ExceptionGroup"}], True),
            ("wrapped", [{"phase": "call", "kind": "builtins.AssertionError"}], True),
            ("setup", [{"phase": "setup", "kind": "builtins.AssertionError"}], True),
            (
                "teardown",
                [
                    {"phase": "call", "kind": "assertion"},
                    {"phase": "teardown", "kind": "builtins.RuntimeError"},
                ],
                False,
            ),
        )
        for index, (name, failures, completed) in enumerate(cases, start=1):
            with self.subTest(failure=name):
                key = f"demo.x_read__mutmut_{index}"
                node = f"test_failure.py::test_{name}"
                result = subprocess.run(  # noqa: S603 - fixed pytest command and isolated local fixture
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-q",
                        "-p",
                        "scripts.validation.mutmut_pytest",
                        node,
                    ],
                    cwd=scratch,
                    capture_output=True,
                    text=True,
                    check=False,
                    env=os.environ
                    | {
                        "PYTHONPATH": str(tooling),
                        "PYTEST_ADDOPTS": "",
                        "MUTANT_UNDER_TEST": key,
                        "NCI_SIP_MUTMUT_TEST_EVIDENCE": str(output),
                    },
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(
                    json.loads(evidence_path(output, key).read_text()),
                    {
                        "key": key,
                        "status": 1,
                        "completed": [node] if completed else [],
                        "failures": [row | {"node": node} for row in failures],
                    },
                )
