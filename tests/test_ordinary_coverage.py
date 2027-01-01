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
    def test_workflow_pdm_stand_in_forwards_explicit_caller_pythonpath(self):
        """Model the pinned PDM's pass-through behavior without claiming to run that PDM."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "src"
            source.mkdir()
            (source / "example.py").write_text("def child():\n    return 'caller-path-visible'\n")
            project = create_project(root / "project")

            pins = [
                line.split()
                for line in (ROOT / "container/pdm-bootstrap-requirements.txt")
                .read_text()
                .splitlines()
                if line.startswith("pdm==")
            ]
            self.assertEqual(len(pins), 1)
            self.assertEqual(pins[0][1:], ["\\"])
            self.assertRegex(pins[0][0], r"^pdm==[0-9]+\.[0-9]+\.[0-9]+$")
            pinned_version = pins[0][0].removeprefix("pdm==")

            binary = root / "bin"
            binary.mkdir()
            stand_in = binary / "pdm"
            stand_in.write_text(
                f"#!{sys.executable}\n"
                "import os\n"
                "import sys\n"
                "if sys.argv[1:] == ['--version']:\n"
                f"    print('PDM, version {pinned_version}')\n"
                "    raise SystemExit(0)\n"
                "args = sys.argv[1:]\n"
                "if not args or args.pop(0) != 'run':\n"
                "    raise SystemExit('stand-in only models pdm run')\n"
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

            reported_version = subprocess.run(  # noqa: S603 - generated local PDM stand-in.
                [str(stand_in), "--version"],
                env=environment,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(
                (reported_version.returncode, reported_version.stdout.strip()),
                (0, f"PDM, version {pinned_version}"),
                reported_version.stderr,
            )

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
