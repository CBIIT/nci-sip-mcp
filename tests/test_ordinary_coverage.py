"""Ordinary PDM test commands combine child coverage without the native engine."""

import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from coverage import CoverageData
from pdm_launch import create_project, pdm_run

ROOT = Path(__file__).resolve().parents[1]
CHILD_SOURCE = "def answer():\n    return True\n\n\ndef child():\n    return 'child-only'\n"


def ordinary_coverage_project(root):
    (root / "src").mkdir()
    (root / "src/example.py").write_text(CHILD_SOURCE)
    (root / "tests").mkdir()
    (root / "acceptance/selftests").mkdir(parents=True)
    create_project(root)
    (root / "acceptance/pyproject.toml").write_bytes(
        (ROOT / "acceptance/pyproject.toml").read_bytes()
    )
    elsewhere = root / "elsewhere"
    elsewhere.mkdir()
    for name in ("tests/test_example.py", "acceptance/selftests/test_harness.py"):
        (root / name).write_text(
            "import subprocess, sys\n"
            "def test_child():\n"
            "    done = subprocess.run([sys.executable, '-c', "
            f"'import example; example.child()'], cwd={str(elsewhere)!r}, timeout=10)\n"
            "    assert done.returncode == 0\n"
        )


def coverage_environment(root):
    return {
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ.get("PATH", ""))),
        "PYTHONPATH": str(root / "src"),
    }


def ordinary_coverage_run(root, command, destination=None):
    env = coverage_environment(root)
    if destination is not None:
        env["COVERAGE_FILE"] = str(destination)
    return pdm_run(
        command,
        "--cov-reset",
        "--cov=example",
        "--cov-fail-under=0",
        "--cov-report=",
        timeout=60,
        project=root,
        environment=env,
    )


class OrdinaryCoverageTest(unittest.TestCase):
    def test_pdm_2301_stand_in_requires_explicit_caller_pythonpath(self):
        """Model PDM 2.30.1 filtering inherited PYTHONPATH before applying --env."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "src"
            source.mkdir()
            (source / "example.py").write_text("def child():\n    return 'caller-path-visible'\n")
            project = create_project(root / "project")

            binary = root / "bin"
            binary.mkdir()
            stand_in = binary / "pdm"
            stand_in.write_text(
                "#!/usr/bin/env python\n"
                "import os\n"
                "import sys\n"
                "args = sys.argv[1:]\n"
                "if not args or args.pop(0) != 'run':\n"
                "    raise SystemExit('stand-in only models pdm run')\n"
                "os.environ.pop('PYTHONPATH', None)\n"
                "while args and args[0] in ('--project', '--working-dir', '--env'):\n"
                "    option, value = args[:2]\n"
                "    del args[:2]\n"
                "    if option == '--env':\n"
                "        key, value = value.split('=', 1)\n"
                "        os.environ[key] = value\n"
                "if not args:\n"
                "    raise SystemExit('missing child command')\n"
                "os.execvpe(args[0], args, os.environ)\n"
            )
            stand_in.chmod(0o755)
            environment = {
                "PATH": os.pathsep.join(
                    (str(binary), str(Path(sys.executable).parent), os.environ.get("PATH", ""))
                ),
                "PYTHONPATH": str(source),
            }

            result = pdm_run(
                "python",
                "-c",
                "import example; print(example.__file__); print(example.child())",
                timeout=10,
                project=project,
                environment=environment,
            )

        self.assertEqual(
            (result.returncode, result.stdout.splitlines()),
            (0, [str(source / "example.py"), "caller-path-visible"]),
            result.stderr,
        )

    def test_ordinary_commands_keep_combined_child_data_in_owned_scratch(self):
        for command, domain in (("test", "unit"), ("acceptance-selftest", "harness")):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                ordinary_coverage_project(root)
                destination = root / "tmp/coverage" / domain / ".coverage"
                for _repeat in range(2):
                    result = ordinary_coverage_run(root, command)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertTrue(destination.is_file(), result.stdout + result.stderr)
                    data = CoverageData(basename=str(destination))
                    data.read()
                    self.assertIn(6, data.lines(str(root / "src/example.py")) or [])
                    self.assertEqual(list(root.rglob(".coverage*")), [destination])

    def test_explicit_data_destination_remains_owned_by_the_consumer(self):
        for command in ("test", "acceptance-selftest"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                ordinary_coverage_project(root)
                destination = root / "consumer/.coverage"
                result = ordinary_coverage_run(root, command, destination)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                data = CoverageData(basename=str(destination))
                data.read()
                self.assertIn(6, data.lines(str(root / "src/example.py")) or [])
                self.assertEqual(list(root.rglob(".coverage*")), [destination])

    def test_missing_project_root_refuses_configuration_before_output(self):
        for name in ("pyproject.toml", "acceptance/pyproject.toml"):
            with self.subTest(config=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                result = subprocess.run(  # noqa: S603 - installed coverage, exact tracked config
                    [
                        sys.executable,
                        "-c",
                        "import coverage,sys; coverage.Coverage(config_file=sys.argv[1])",
                        str(ROOT / name),
                    ],
                    cwd=root,
                    env=coverage_environment(root),
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PDM_PROJECT_ROOT", result.stderr)
                self.assertEqual(list(root.rglob(".coverage*")), [])
                settings = tomllib.loads((ROOT / name).read_text())["tool"]["coverage"]["run"]
                domain = "unit" if name == "pyproject.toml" else "harness"
                self.assertEqual(
                    settings["data_file"], f"${{PDM_PROJECT_ROOT?}}/tmp/coverage/{domain}/.coverage"
                )
