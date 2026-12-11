"""The runner owns the test paths, prepared fixture environment and engine configuration."""

import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.validation import mutmut_run
from scripts.validation.mutation_diff import git
from scripts.validation.mutmut_run import engine_config, engine_environment
from scripts.validation.mutmut_verdict import evidence_path


class MutmutRunTest(unittest.TestCase):
    def test_engine_reports_progress_before_exit_and_retains_the_raw_failure(self):
        # The fake engine waits for the CI observer to acknowledge progress before it exits.
        project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        evidence = project / "evidence"
        evidence.mkdir()
        progress = "\r⠋ 1/2  🎉 1\rwaiting\n"
        failure = "failed engine diagnostic\n"
        fake_engine = project / "mutmut"
        fake_engine.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            f"print({progress!r}, end='', flush=True)\n"
            "sys.stdin.readline()\n"
            "assert sys.argv[1:] == ['run', '--max-children', '2', 'demo.x_read__mutmut_*']\n"
            f"print({failure!r}, end='', file=sys.stderr)\n"
            "raise SystemExit(7)\n"
        )
        fake_engine.chmod(0o700)
        driver = (
            "import subprocess, sys\n"
            "from pathlib import Path\n"
            "from scripts.validation import mutmut_run\n"
            "mutmut_run.sys.executable = str(Path.cwd() / 'python')\n"
            "try:\n"
            "    mutmut_run.execute_engine(Path.cwd(), 'unit', Path('evidence').resolve(),\n"
            "                              ['demo.x_read__mutmut_*'])\n"
            "except subprocess.CalledProcessError as error:\n"
            "    raise SystemExit(error.returncode) from None\n"
        )
        tooling = Path(__file__).resolve().parents[1]
        with subprocess.Popen(  # noqa: S603 - fixed Python probe and temporary working copy
            [sys.executable, "-c", driver],
            cwd=project,
            env=os.environ | {"PYTHONPATH": str(tooling)},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as child:
            ready, _, _ = select.select([child.stdout], [], [], 10)
            observed = child.stdout.readline() if ready else ""
            _output, errors = child.communicate("continue\n", timeout=10)
        self.assertIn("Mutmut progress: 1/2", observed, errors)
        self.assertRegex(observed, r"\d+\.\d+ mutants/s")
        self.assertEqual(child.returncode, 7, errors)
        self.assertEqual((evidence / "mutmut.log").read_bytes(), (progress + failure).encode())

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
                        "process_isolation": "forkserver",
                        "forkserver_warmup": "none",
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

    def test_acceptance_leg_imports_the_target_from_its_spec_and_fixture_layout(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        module = "acceptance/src/fixture_reader/__init__.py"
        for name, content in (
            ("spec/probe.txt", "spec\n"),
            ("acceptance/fixtures/probe.txt", "fixture\n"),
            (
                module,
                (
                    "from pathlib import Path\n"
                    "HERE = Path(__file__)\n"
                    "def read():\n"
                    "    spec = HERE.parents[3] / 'spec/probe.txt'\n"
                    "    fixture = HERE.parents[2] / 'fixtures/probe.txt'\n"
                    "    return spec.read_text() + fixture.read_text()\n"
                ),
            ),
        ):
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content)
        git(root, "init", "-q")
        git(root, "add", ".")
        git(
            root,
            "-c",
            "user.name=Test role",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        head = git(root, "rev-parse", "HEAD").strip()
        output = root / "evidence"
        output.mkdir()
        with (
            patch.object(
                mutmut_run,
                "engine_inputs",
                return_value=(
                    {"fixture_reader.x_read": {"tests/t.py::test_x"}},
                    {"tests/t.py::test_x": 1},
                ),
            ),
            patch.object(mutmut_run, "execute_engine", self.check_acceptance_import),
        ):
            self.assertTrue(
                mutmut_run.run_domain(
                    root,
                    head,
                    Path("acceptance"),
                    "unit",
                    root,
                    [{"file": module, "functions": ["read"]}],
                    output,
                )
            )
        self.assertEqual((output / "raw" / (module + ".meta")).read_text(), "{}")

    def check_acceptance_import(self, project, domain, _evidence, patterns=()):
        env = engine_environment(project, domain)
        mutants = project / "mutants"
        # Furnish the staged inputs at the third-party engine boundary, then import as its
        # Python child does. The target marker distinguishes it from the unchanged peer copy.
        for source in ("src", "repo"):
            shutil.copytree(project / source, mutants / source, dirs_exist_ok=True)
        target = mutants / "src/fixture_reader/__init__.py"
        with target.open("a") as stream:
            stream.write("TARGET = 'selected'\n")
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from fixture_reader import TARGET, read; print(TARGET); print(read(), end='')",
            ],
            cwd=mutants,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "selected\nspec\nfixture\n")
        self.assertEqual(patterns, ["fixture_reader.x_read__mutmut_*"])
        target.with_suffix(".py.meta").write_text("{}")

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

    def test_exact_key_shard_plan_balances_baseline_costs_and_excludes_other_owners(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source = Path("src/demo.py")
        meta = root / "mutants/src/demo.py.meta"
        meta.parent.mkdir(parents=True)
        slow = "demo.x_slow__mutmut_1"
        medium = "demo.x_medium__mutmut_1"
        quick = "demo.x_quick__mutmut_1"
        skipped = "demo.x_skipped__mutmut_1"
        keys = (quick, medium, "demo.x_other__mutmut_1", skipped, slow)
        meta.write_text(json.dumps({"exit_code_by_key": dict.fromkeys(keys)}))
        routes = {
            "demo.x_slow": {"one"},
            "demo.x_medium": {"two", "three"},
            "demo.x_quick": {"four"},
            "demo.x_skipped": set(),
        }
        durations = {"one": 5.0, "two": 2.0, "three": 1.0, "four": 1.0}
        with patch("mutmut.__main__.create_file_mutants", return_value=SimpleNamespace(error=None)):
            self.assertEqual(
                mutmut_run.shard_keys(root, [source], routes, durations, 2),
                [[slow], [medium, quick, skipped]],
            )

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

    def test_pytest_evidence_distinguishes_excluded_causes_and_failure_phases(self):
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
            "    except ConnectError:\n        raise AssertionError('child') from None\n"
            "def test_setup(broken):\n    assert True\n"
            "def test_teardown(cleanup):\n    assert False\n"
        )
        tooling = Path(__file__).resolve().parents[1]
        cases = (
            ("assertion", (("call", "exception"),), True),
            ("connection", (("call", "connection"),), True),
            ("wrapped", (("call", "connection"),), True),
            ("setup", (("setup", "exception"),), True),
            (
                "teardown",
                (("call", "exception"), ("teardown", "exception")),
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
                report = json.loads(evidence_path(output, key).read_text())
                self.assertEqual((report["key"], report["status"]), (key, 1))
                self.assertEqual(report["completed"], [node] if completed else [])
                self.assertEqual(
                    [
                        (row["node"], row["phase"], row.get("category"))
                        for row in report["failures"]
                    ],
                    [(node, phase, category) for phase, category in failures],
                )

    def test_pytest_records_each_closed_timeout_and_connection_exclusion(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cases = {
            "ordinary": ("TypeError()", "exception"),
            "python_timeout": ("TimeoutError()", "timeout"),
            "socket_timeout": ("socket.timeout()", "timeout"),
            "command_timeout": ("TimeoutExpired('owned child', 1)", "timeout"),
            "http_timeout": ("ReadTimeout('no response')", "timeout"),
            "platform_timeout": ("UpstreamTimeoutError('no response')", "timeout"),
            "platform_deadline": ("CallDeadlineError(1, None, (1, 2, 3))", "timeout"),
            "harness_deadline": ("RequestPolicyError('deadline')", "timeout"),
            "mcp_deadline": ("MCPError(REQUEST_TIMEOUT, 'no reply')", "timeout"),
            "child_connect": ("ConnectError('refused')", "connection"),
            "child_pipe": ("BrokenPipeError()", "connection"),
            "child_reset": ("ConnectionResetError()", "connection"),
            "child_closed_stream": ("ClosedResourceError()", "connection"),
            "child_broken_stream": ("BrokenResourceError()", "connection"),
            "child_mcp_closed": ("MCPError(CONNECTION_CLOSED, 'child closed')", "connection"),
            "mixed_group": (
                (
                    "ExceptionGroup('mixed', [BrokenPipeError(), "
                    "ExceptionGroup('inner', [TimeoutError()])])"
                ),
                "timeout",
            ),
        }
        (scratch / "test_cases.py").write_text(
            "import socket\n"
            "from subprocess import TimeoutExpired\n"
            "from anyio import BrokenResourceError, ClosedResourceError\n"
            "from httpx2 import ConnectError, ReadTimeout\n"
            "from mcp.shared.exceptions import MCPError\n"
            "from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT\n"
            "from nci_sip_mcp.bounds import CallDeadlineError\n"
            "from nci_sip_mcp.errors import RequestPolicyError\n"
            "from nci_sip_mcp.http_client import UpstreamTimeoutError\n"
            + "".join(
                f"def test_{name}():\n    raise {expression}\n"
                for name, (expression, _) in cases.items()
            )
        )
        report = self.pytest_receipt(scratch, "test_cases.py")
        self.assertEqual(
            {(row["node"], row["phase"]): row.get("category") for row in report["failures"]},
            {
                (f"test_cases.py::test_{name}", "call"): category
                for name, (_, category) in cases.items()
            },
        )

    def test_pytest_retains_collection_deadline_before_discarding_the_exception(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (scratch / "test_import.py").write_text("raise TimeoutError('collection deadline')\n")
        report = self.pytest_receipt(scratch, "test_import.py", "-x", status=2)
        self.assertEqual(report["completed"], [])
        self.assertEqual(
            report["failures"],
            [
                {
                    "node": "test_import.py",
                    "phase": "collection",
                    "kind": "builtins.TimeoutError",
                    "category": "timeout",
                }
            ],
        )

    def pytest_receipt(self, scratch, node, *flags, status=1):
        tooling = Path(__file__).resolve().parents[1]
        output = scratch / "evidence"
        key = "demo.x_read__mutmut_1"
        result = subprocess.run(  # noqa: S603 - fixed pytest command and owned offline case
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:rerunfailures",
                "-p",
                "scripts.validation.mutmut_pytest",
                node,
                *flags,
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
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return json.loads(evidence_path(output, key).read_text())
