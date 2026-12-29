"""Image declarations drive the actual entry point and executable HTTP probes."""

import ast
import io
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch
from urllib.error import HTTPError, URLError

import httpx2
import yaml
from scripts import container_smoke

from fakes import ServerTestCase, closed_proxy_environment, concept
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.indexing import LocalIndex
from test_index import normalized


def image_environment():
    environment = {}
    for line in Path("Dockerfile").read_text().replace("\\\n", " ").splitlines():
        if line.startswith("ENV "):
            for field in shlex.split(line.removeprefix("ENV ")):
                if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=.*", field):
                    raise ValueError(f"Unsupported Docker ENV declaration: {line}")
                name, value = field.split("=", 1)
                environment[name] = value
    return environment


def startup(process, port):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return
        try:
            response = httpx2.get(f"http://127.0.0.1:{port}/health", timeout=0.2, trust_env=False)
        except httpx2.TransportError:
            continue
        if response.status_code == HTTPStatus.OK:
            return
    raise TimeoutError("Entry point neither exited nor answered HTTP health")


@contextmanager
def entry_point(environment):
    with TemporaryDirectory() as directory, socket.create_server(("127.0.0.1", 0)) as listener:
        index = LocalIndex(Path(directory))
        index.upsert_concepts(normalized([concept("C1")]), None, HashingEmbeddingProvider())
        port = listener.getsockname()[1]
        controlled = environment | {
            "PATH": os.environ["PATH"],
            # Keep the launcher-selected source (including a mutation snapshot) in children.
            "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
            "NCI_SIP_DATA_DIR": directory,
            "NCI_SIP_EMBEDDING_PROVIDER": "hashing",
            "NCI_SIP_EMBEDDING_MODEL": "hashing",
            "NCI_SIP_HTTP_HOST": "127.0.0.1",
            "NCI_SIP_HTTP_PORT": str(port),
            "NCI_SIP_HTTP_FD": str(listener.fileno()),
        }
        with Path(directory, "stderr").open("w+") as stderr:
            process = subprocess.Popen(
                [sys.executable, "-m", "nci_sip_mcp.container_entry"],
                env=controlled,
                pass_fds=(listener.fileno(),),
                stdout=subprocess.DEVNULL,
                stderr=stderr,
            )
            try:
                startup(process, port)
                yield process, port, stderr
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)


class ImageStartupTest(unittest.TestCase):
    def test_entry_point_runs_the_source_selected_by_the_test_process(self):
        with TemporaryDirectory() as directory:
            package = Path(directory, "nci_sip_mcp")
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "container_entry.py").write_text(
                'import sys\nprint("selected-entry-point", file=sys.stderr)\n'
                "raise SystemExit(42)\n",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"PYTHONPATH": directory}),
                entry_point(image_environment()) as (process, _port, stderr),
            ):
                self.assertEqual(process.returncode, 42)
                stderr.seek(0)
                self.assertEqual(stderr.read(), "selected-entry-point\n")

    def test_image_without_auth_integration_refuses_before_serving(self):
        with entry_point(image_environment()) as (process, _port, stderr):
            self.assertIsNotNone(
                process.poll(), "Image defaults started without an authentication integration"
            )
            self.assertNotEqual(process.returncode, 0)
            stderr.seek(0)
            refusal = json.loads(stderr.read())
            self.assertEqual(refusal["event"], "container_startup_failed")
            self.assertEqual(refusal["parameter"], "NCI_SIP_HTTP_AUTH_FACTORY")
            # The image check of the release looks for this text.
            self.assertIn(container_smoke.AUTH_REFUSAL, json.dumps(refusal, separators=(",", ":")))

    def test_explicit_local_consumers_serve_health_and_readiness(self):
        compose = yaml.safe_load(Path("container/compose.local.yaml").read_text())["services"][
            "mcp"
        ]
        command = container_smoke.mounted("image", Path("assets"))
        smoke = dict(command[i + 1].split("=", 1) for i, arg in enumerate(command) if arg == "-e")
        self.assertTrue(all(port.startswith("127.0.0.1:") for port in compose["ports"]))
        for consumer in (compose["environment"], smoke):
            with self.subTest(consumer=consumer):
                self.assertEqual(consumer.get("NCI_SIP_HTTP_AUTH_MODE"), "trusted-local")
                with entry_point(image_environment() | consumer) as (process, port, stderr):
                    stderr.seek(0)
                    self.assertIsNone(process.poll(), stderr.read())
                    for path, status in (("health", "ok"), ("ready", "ready")):
                        with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/{path}", timeout=3
                        ) as reply:
                            self.assertEqual(json.load(reply), {"status": status})


class ImageProbeTest(ServerTestCase):
    @staticmethod
    def image_probe_flags():
        declaration = next(
            line
            for line in Path("Dockerfile").read_text().splitlines()
            if line.startswith("HEALTHCHECK ")
        )
        return dict(
            token.removeprefix("--").replace("-", "_").split("=", 1)
            for token in shlex.split(declaration.partition(" CMD ")[0])[1:]
        )

    def test_probe_budgets_cover_cold_start_and_allow_transient_failures(self):
        flags = self.image_probe_flags()
        compose = yaml.safe_load(Path("container/compose.local.yaml").read_text())["services"][
            "mcp"
        ]["healthcheck"]
        for key in ("interval", "timeout", "start_period", "retries"):
            self.assertEqual(str(compose[key]), flags[key], key)
        seconds = {
            key: float(flags[key].removesuffix("s"))
            for key in ("interval", "timeout", "start_period")
        }
        self.assertGreaterEqual(seconds["start_period"], container_smoke.STARTUP_SECONDS)
        self.assertGreaterEqual(int(flags["retries"]), 2)
        self.assertGreater(seconds["interval"], seconds["timeout"])
        self.assertLessEqual(seconds["interval"], container_smoke.STARTUP_SECONDS)
        for _path, command in self.commands():
            request = self.probe_request(command)
            options = {value.arg: ast.literal_eval(value.value) for value in request.keywords}
            self.assertLess(options["timeout"], seconds["timeout"])

    @staticmethod
    def probe_request(command):
        calls = [node for node in ast.walk(ast.parse(command[-1])) if isinstance(node, ast.Call)]
        return next(
            node
            for node in calls
            if isinstance(node.func, ast.Attribute) and node.func.attr == "open"
        )

    def test_probes_without_port_override_use_the_exposed_image_port(self):
        exposed = next(
            line.removeprefix("EXPOSE ")
            for line in Path("Dockerfile").read_text().splitlines()
            if line.startswith("EXPOSE ")
        )
        for expected, command in self.commands():
            response = io.BytesIO()
            with (
                self.subTest(path=expected),
                patch.dict(os.environ, {}, clear=True),
                patch.object(
                    urllib.request.OpenerDirector, "open", return_value=response
                ) as opened,
            ):
                # Execute the tracked declaration with only its network boundary controlled.
                exec(compile(command[-1], "<declared-image-probe>", "exec"), {})  # noqa: S102
                self.assertEqual(
                    opened.call_args_list,
                    [call(f"http://127.0.0.1:{exposed}{expected}", timeout=3)],
                )
                self.assertTrue(response.closed)

    def test_every_declared_probe_reaches_its_server_despite_a_configured_proxy(self):
        def image(name):
            text = Path(name).read_text()
            return json.loads(re.search(r"^HEALTHCHECK .* CMD (.+)$", text, re.MULTILINE)[1])

        services = yaml.safe_load(Path("container/compose.local.yaml").read_text())["services"]
        relay_probe_port = 8082
        probes = (
            (image("Dockerfile"), None, "/health"),
            (image("container/Admin.Dockerfile"), 8081, "/health"),
            (image("container/Docs.Dockerfile"), 8080, "/health"),
            (services["admin-ingress"]["healthcheck"]["test"][1:], relay_probe_port, "/health"),
            (services["mcp"]["healthcheck"]["test"][1:], None, "/ready"),
        )
        server = self.serve()
        port = server.server_port
        with closed_proxy_environment() as environment:
            for number, ((_python, flag, code), fixed_port, path) in enumerate(probes, start=1):
                with self.subTest(probe=number):
                    # A companion declares a fixed port; the server image reads its setting.
                    local = code.replace(f"127.0.0.1:{fixed_port}/", f"127.0.0.1:{port}/")
                    ran = subprocess.run(  # noqa: S603 - the declared probe itself
                        [sys.executable, flag, local],
                        env=environment | {"NCI_SIP_HTTP_PORT": str(port)},
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=30,
                    )
                    self.assertEqual(ran.returncode, 0, ran.stderr)
                    self.assertEqual((len(server.seen), server.seen[-1][0]), (number, path))
                    if fixed_port == relay_probe_port:
                        self.assertEqual(server.seen[-1][1]["host"], "127.0.0.1:8081")

    def commands(self):
        declaration = next(
            (
                line
                for line in Path("Dockerfile").read_text().splitlines()
                if line.startswith("HEALTHCHECK ")
            ),
            "",
        )
        self.assertIn(" CMD ", declaration, "The image must declare an executable health probe")
        image = json.loads(declaration.partition(" CMD ")[2])
        self.assertEqual(
            image,
            [
                "python",
                "-c",
                (
                    "import os, urllib.request; "
                    "urllib.request.build_opener(urllib.request.ProxyHandler({}))"
                    ".open('http://127.0.0.1:' + "
                    "os.getenv('NCI_SIP_HTTP_PORT', '8000') + '/health', timeout=3).close()"
                ),
            ],
        )
        compose = yaml.safe_load(Path("container/compose.local.yaml").read_text())["services"][
            "mcp"
        ]
        ready = compose["healthcheck"]["test"]
        return (("/health", image), ("/ready", ready[1:]))

    def test_declared_probes_use_port_override_and_do_not_swallow_failures(self):
        port = "8123"
        for expected, command in self.commands():
            url = f"http://127.0.0.1:{port}{expected}"
            for failure in (HTTPError(url, 503, "Not ready", {}, None), URLError("unreachable")):
                with (
                    self.subTest(path=expected, failure=failure),
                    patch.dict(os.environ, {"NCI_SIP_HTTP_PORT": port}, clear=True),
                    patch.object(
                        urllib.request.OpenerDirector, "open", side_effect=failure
                    ) as opened,
                    self.assertRaises(type(failure)) as raised,
                ):
                    # The declared Python command must fail when the HTTP operation fails.
                    exec(compile(command[-1], "<declared-image-probe>", "exec"), {})  # noqa: S102
                self.assertIs(raised.exception, failure)
                self.assertEqual(opened.call_args_list, [call(url, timeout=3)])
