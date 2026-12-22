"""Companion image inputs must exclude checkout credentials and operational evidence."""

import ast
import json
import os
import select
import shutil
import subprocess
import sys
import unittest
import urllib.request
import venv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pdm_launch import child_environment, create_project
from scripts.companion_context import _wheels, prepare_context
from scripts.operator_source import head_commit
from scripts.processes import stop


class CompanionContextTest(unittest.TestCase):
    def test_companion_wheels_use_root_backend_despite_acceptance_saved_python(self):
        with TemporaryDirectory() as directory:
            scratch = Path(directory).resolve()
            root = scratch / "source"
            empty = scratch / "empty"
            venv.EnvBuilder().create(empty)
            self.wheel_project(root, "nci-sip-mcp", sys.executable)
            self.wheel_project(root / "acceptance", "nci-sip-acceptance", empty / "bin/python")
            output = scratch / "wheels"
            # Keep this probe offline while exercising the real PDM interpreter selection.
            index = scratch / "index"
            index.mkdir()
            env = child_environment(scratch / "home", os.environ) | {"PDM_PYPI_URL": index.as_uri()}
            with (
                patch.dict(os.environ, env, clear=True),
                patch("scripts.companion_context.build_wheel"),
                patch("scripts.companion_context.verify_staged"),
            ):
                _wheels(root, output)
            self.assertEqual(
                {wheel.name for wheel in output.glob("*.whl")},
                {"nci_sip_mcp-1.0-py3-none-any.whl", "nci_sip_acceptance-1.0-py3-none-any.whl"},
            )

    @staticmethod
    def wheel_project(root: Path, name: str, interpreter: Path | str) -> None:
        create_project(
            root,
            interpreter=interpreter,
            pyproject=(
                '[build-system]\nrequires = ["pdm-backend>=2.4"]\nbuild-backend = "pdm.backend"\n'
                f'[project]\nname = "{name}"\nversion = "1.0"\nrequires-python = ">=3.14"\n'
            ),
        )
        package = root / "src" / name.replace("-", "_")
        package.mkdir(parents=True)
        (package / "__init__.py").touch()

    def test_dependency_lock_drift_does_not_produce_an_image_context(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "container").mkdir()
            (root / "pdm.lock").write_bytes(Path("pdm.lock").read_bytes())
            (root / "container/companion-requirements.txt").write_text("stale dependencies")
            output = root / "context"
            with (
                patch("scripts.companion_context.clean_commit", return_value="a" * 40),
                self.assertRaisesRegex(ValueError, "lock drifted"),
            ):
                prepare_context(root, output)
            self.assertFalse(output.exists())

    @staticmethod
    def site(_root, output):
        output.mkdir()
        (output / "index.html").write_text("Public documentation")

    @staticmethod
    def wheels(_root, output):
        output.mkdir()
        (output / "runtime.whl").write_bytes(b"built package")

    def test_only_fixed_runtime_paths_and_public_site_enter_separate_contexts(self):
        root = Path.cwd()
        commit = head_commit(root)
        with TemporaryDirectory() as directory:
            output = Path(directory) / "context"
            with (
                patch("scripts.companion_context.clean_commit", return_value=commit),
                patch("scripts.companion_context.build_site", side_effect=self.site),
                patch("scripts.companion_context._wheels", side_effect=self.wheels),
            ):
                prepare_context(root, output)
            manifest = json.loads((output / "admin/bundle/operator-source.json").read_text())
            self.assertEqual(manifest["commit"], commit)
            self.assertTrue((output / "admin/app/src/nci_sip_mcp/cli.py").is_file())
            self.assertFalse((output / "admin/app/.git").exists())
            self.assertFalse((output / "admin/app/tmp").exists())
            self.assertEqual(
                (output / "admin/app/docs/site-assets/fonts/open-sans.ttf").read_bytes(),
                (root / "docs/site-assets/fonts/open-sans.ttf").read_bytes(),
            )
            site_assets = output / "admin/app/docs/site-assets"
            self.assertEqual(
                sorted(entry.name for entry in site_assets.iterdir() if entry.is_file()),
                ["ncids.css", "portal.css", "zensical.toml"],
            )
            for name in ("ncids.css", "portal.css", "zensical.toml"):
                self.assertEqual(
                    (site_assets / name).read_bytes(),
                    (root / "docs/site-assets" / name).read_bytes(),
                )
            self.assertFalse((output / "admin/app/docs/upstream").exists())
            self.assertEqual((output / "docs/site/index.html").read_text(), "Public documentation")
            self.assertEqual(
                {p.name for p in (output / "docs").iterdir()},
                {"site", "Dockerfile", "scripts"},
            )
            self.assertEqual(
                {p.name for p in (output / "docs/scripts").iterdir()},
                {"processes.py", "static_server.py", "companion_relay.py"},
            )

    def test_source_change_during_build_leaves_no_publishable_context(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "context"
            with (
                patch("scripts.companion_context.clean_commit", side_effect=["a" * 40, "b" * 40]),
                patch("scripts.companion_context._populate"),
                self.assertRaisesRegex(ValueError, "changed"),
            ):
                prepare_context(Path.cwd(), output)
            self.assertFalse(output.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])

    # Keep workstation Git settings out of both fixture creation and the real status check.
    @patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    def test_dirty_checkout_is_rejected_before_context_creation(self):
        git = shutil.which("git")
        if git is None:
            self.fail("Git is required to create the scratch companion checkout")
        executable = str(Path(git).resolve())
        with TemporaryDirectory() as directory:
            workspace = Path(directory)
            root = workspace / "repo"
            (root / "container").mkdir(parents=True)
            for path in ("pdm.lock", "container/companion-requirements.txt"):
                shutil.copyfile(ROOT / path, root / path)
            tracked = root / "README.md"
            tracked.write_text("committed\n", encoding="utf-8")
            for command in (
                ("init", "-q"),
                ("add", "--all"),
                ("commit", "-qm", "companion context fixture"),
            ):
                subprocess.run(  # noqa: S603 - fixed Git commands in a scratch repository.
                    [
                        executable,
                        "-c",
                        "user.name=Test role",
                        "-c",
                        "user.email=test@example.invalid",
                        "-c",
                        "commit.gpgsign=false",
                        "-c",
                        "core.hooksPath=/dev/null",
                        *command,
                    ],
                    cwd=root,
                    check=True,
                    timeout=10,
                )

            with patch("scripts.companion_context._populate"):
                clean_output = workspace / "clean-context"
                prepare_context(root, clean_output)
                self.assertTrue(clean_output.is_dir())

                tracked.write_text("uncommitted\n", encoding="utf-8")
                dirty_output = workspace / "dirty" / "context"
                with self.assertRaisesRegex(
                    ValueError, "^Commit all companion source changes before packaging$"
                ):
                    prepare_context(root, dirty_output)
                self.assertFalse(dirty_output.parent.exists())

    def test_existing_output_preserves_human_content(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "keep").write_text("human")
            with self.assertRaises(FileExistsError):
                prepare_context(Path.cwd(), output)
            self.assertEqual((output / "keep").read_text(), "human")


ROOT = Path(__file__).resolve().parents[1]
DOCS_DOCKERFILE = ROOT / "container/Docs.Dockerfile"


def _dockerfile_lines(keyword):
    return [
        line.split(maxsplit=1)[1]
        for line in DOCS_DOCKERFILE.read_text().splitlines()
        if line.startswith(keyword + " ")
    ]


def _locally(argument: str, image: Path) -> str:
    """One entrypoint argument as it runs outside the image: paths under `image`."""
    if argument == "python3.14":
        return sys.executable
    if argument.startswith("/"):
        return str(image / argument.lstrip("/"))
    return {"0.0.0.0": "127.0.0.1", "8080": "0"}.get(argument, argument)  # noqa: S104


class DocsImageTest(unittest.TestCase):
    def _health(self, image: Path) -> bytes:
        arguments = json.loads(_dockerfile_lines("ENTRYPOINT")[0])
        command = [_locally(argument, image) for argument in arguments]
        workdir = image / (_dockerfile_lines("WORKDIR") or ["/"])[0].lstrip("/")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with subprocess.Popen(  # noqa: S603 - the interpreter and entrypoint are fixed above
            command,
            cwd=workdir,
            env={"PATH": os.environ["PATH"]},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as server:
            try:
                if server.stdout is None:
                    self.fail("Documentation child had no stdout pipe")
                self.assertTrue(
                    select.select([server.stdout], [], [], 10)[0],
                    "Documentation child did not report its bound endpoint",
                )
                started = json.loads(server.stdout.readline())
                port = started["port"]
                self.assertIs(type(port), int)
                self.assertGreaterEqual(port, 1)
                self.assertLessEqual(port, 65535)
                self.assertEqual(
                    started,
                    {"event": "documentation_listening", "host": "127.0.0.1", "port": port},
                )
                with opener.open(f"http://127.0.0.1:{port}/health", timeout=3) as reply:
                    return reply.read()
            finally:
                stop(server)

    def test_docs_dockerfile_ships_the_scripts_package_and_runs_the_module(self):
        self.assertEqual(_dockerfile_lines("COPY"), ["site /site", "scripts /app/scripts"])
        self.assertEqual(_dockerfile_lines("WORKDIR"), ["/app"])
        self.assertEqual(
            _dockerfile_lines("ENTRYPOINT"),
            [
                (
                    '["python3.14", "-m", "scripts.static_server", "--directory", "/site", '
                    '"--host", "0.0.0.0", "--port", "8080"]'
                )
            ],
        )

    def test_scripts_processes_imports_only_the_standard_library(self):
        # The Docs image has no installed packages; processes.py ships beside the servers.
        nodes = list(ast.walk(ast.parse((ROOT / "scripts/processes.py").read_text())))
        modules = {
            a.name.split(".")[0] for n in nodes if isinstance(n, ast.Import) for a in n.names
        }
        modules |= {
            n.module.split(".")[0] for n in nodes if isinstance(n, ast.ImportFrom) and n.module
        }
        self.assertEqual(modules - set(sys.stdlib_module_names), set())

    def test_docs_image_entrypoint_serves_health_from_the_built_context(self):
        with TemporaryDirectory() as directory:
            context = Path(directory) / "context"
            image = Path(directory) / "image"
            with (
                patch("scripts.companion_context.clean_commit", return_value=head_commit(ROOT)),
                patch(
                    "scripts.companion_context.build_site", side_effect=CompanionContextTest.site
                ),
                patch("scripts.companion_context._wheels", side_effect=CompanionContextTest.wheels),
            ):
                prepare_context(ROOT, context)
            for copy in _dockerfile_lines("COPY"):
                source, target = copy.split()
                destination = image / target.lstrip("/")
                destination.parent.mkdir(parents=True, exist_ok=True)
                origin = context / "docs" / source
                if origin.is_dir():
                    shutil.copytree(origin, destination)
                else:
                    shutil.copyfile(origin, destination)
            self.assertEqual(self._health(image), b'{"status":"ok","service":"documentation"}')


class AdminImageTest(unittest.TestCase):
    def test_admin_dockerfile_copies_the_context_in_exactly_these_steps(self):
        lines = (ROOT / "container/Admin.Dockerfile").read_text().splitlines()
        self.assertEqual(
            [line for line in lines if line.startswith("COPY ")],
            [
                "COPY requirements.txt /build/requirements.txt",
                "COPY wheels/*.whl /build/",
                "COPY wheels/terminology-index.txt /build/terminology-index.txt",
                "COPY --from=dependencies /opt/venv /opt/venv",
                "COPY app /app",
                "COPY bundle/operator-source.* /app/",
            ],
        )
        self.assertIn("WORKDIR /app", lines)

    def test_admin_installs_the_terminology_wheel_by_hash_without_network(self):
        lines = (ROOT / "container/Admin.Dockerfile").read_text().splitlines()
        commands = [
            line for line in lines if line.startswith("RUN ") and "terminology-index" in line
        ]
        self.assertEqual(
            commands,
            [
                (
                    "RUN --network=none cd /build && /opt/venv/bin/python -m pip install "
                    "--no-deps --no-index --no-compile --require-hashes -r terminology-index.txt"
                )
            ],
        )
