"""Startup overrides preserve the same protocol and configuration protections."""

import asyncio
import json
import logging
import os
import re
import socket
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import httpx2
from mcp.client import Client
from mcp.server.mcpserver import MCPServer

from nci_sip_mcp import container_entry
from nci_sip_mcp.audit import JsonFormatter
from nci_sip_mcp.config import Settings
from nci_sip_mcp.transport import create_http_app
from test_server import ServerFixture


class AuthorityConfigurationTest(unittest.TestCase):
    def test_programmatic_empty_allowlists_are_rejected(self):
        for field, variable in (
            ("http_allowed_hosts", "NCI_SIP_HTTP_ALLOWED_HOSTS"),
            ("http_allowed_origins", "NCI_SIP_HTTP_ALLOWED_ORIGINS"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, variable):
                Settings(**{field: ()})


class StartupBoundaryTest(ServerFixture):
    def test_required_auth_stdio_rejects_image_startup_before_loading_assets(self):
        """Given required auth and stdio transport,
        when the image entrypoint reads those settings,
        then startup rejects before assets and logs only the setting name.
        """
        logging.disable(logging.NOTSET)
        index = Mock()
        index.get_active_manifest.return_value = None
        with (
            patch.dict(
                os.environ,
                {"NCI_SIP_HTTP_AUTH_MODE": "required", "NCI_SIP_TRANSPORT": "stdio"},
                clear=True,
            ),
            patch.object(container_entry, "prepared_index", return_value=index) as prepare,
            patch.object(container_entry, "create_mcp") as create,
            patch.object(container_entry, "prepared_http") as http,
            self.assertLogs("nci_sip_mcp.container_entry", level="ERROR") as logs,
        ):
            self.assertEqual(container_entry.main(), 1)
        prepare.assert_not_called()
        create.assert_not_called()
        http.assert_not_called()
        records = [json.loads(JsonFormatter().format(record)) for record in logs.records]
        self.assertEqual(
            [
                (record["event"], record["asset"], record["errorType"], record["parameter"])
                for record in records
            ],
            [("container_startup_failed", "settings", "ValueError", "NCI_SIP_HTTP_AUTH_MODE")],
        )
        self.assertNotIn("required", json.dumps(records))
        self.assertNotIn("stdio", json.dumps(records))

    def test_required_auth_http_starts_the_protected_application(self):
        async def exercise(app):
            headers = {
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            }
            initialize = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "startup-test", "version": "1"},
                },
            }
            async with (
                app.router.lifespan_context(app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    base_url="http://127.0.0.1:8000",
                ) as client,
            ):
                refused = await client.post("/mcp", headers=headers, json=initialize)
                accepted = await client.post(
                    "/mcp",
                    headers=headers | {"Authorization": "Bearer synthetic"},
                    json=initialize,
                )
            return refused.status_code, accepted.status_code

        def launch(app, **_options):
            self.responses = asyncio.run(exercise(app))

        with (
            patch.dict(
                os.environ,
                {
                    "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
                    "NCI_SIP_TRANSPORT": "streamable-http",
                    "NCI_SIP_HTTP_SESSIONS": "stateless",
                    "NCI_SIP_HTTP_AUTH_MODE": "required",
                    "NCI_SIP_HTTP_AUTH_FACTORY": "test_http_access:integration",
                    "NCI_SIP_EVS_STARTS_PER_SECOND": "4",
                    "NCI_SIP_CADSR_STARTS_PER_SECOND": "4",
                    "NCI_SIP_SSIS_STARTS_PER_SECOND": "4",
                },
                clear=True,
            ),
            patch.object(container_entry, "configure_logging"),
            patch("uvicorn.run", side_effect=launch),
        ):
            self.assertEqual(container_entry.main(), 0)
        self.assertEqual(self.responses, (401, 200))

    def test_optional_index_stdio_override_serves_the_protocol_without_an_active_build(self):
        settings = replace(self.settings, transport="stdio", http_require_index=False)
        answers = []

        async def exchange(server):
            async with Client(server) as client:
                return await client.call_tool(
                    "search_concepts",
                    {
                        "terminology": "ncit",
                        "release": "26.06e",
                        "query": "neoplasm",
                        "mode": "semantic",
                    },
                )

        def serve(server):
            answers.append(asyncio.run(exchange(server)))

        with (
            patch.object(container_entry.Settings, "from_env", return_value=settings),
            patch.object(MCPServer, "run", serve),
            patch.object(
                container_entry, "prepared_http", side_effect=AssertionError("stdio selected")
            ),
        ):
            self.assertEqual(container_entry.main(), 0)
        (answer,) = answers
        self.assertTrue(answer.is_error)
        self.assertEqual(
            json.loads(answer.content[0].text)["error"]["code"], "capability_unavailable"
        )
        self.assertIsNone(self.context.index.get_active_manifest())
        self.assertFalse(self.local_index.store.path.exists())

    def test_http_middleware_forwards_application_startup_and_shutdown(self):
        app = create_http_app(self.settings, context=self.context)

        async def scenario():
            incoming = asyncio.Queue()
            incoming.put_nowait({"type": "lifespan.startup"})
            incoming.put_nowait({"type": "lifespan.shutdown"})
            sent = []

            async def send(message):
                sent.append(message)

            await app({"type": "lifespan", "asgi": {"version": "3.0"}}, incoming.get, send)
            return sent

        self.assertEqual(
            asyncio.run(scenario()),
            [{"type": "lifespan.startup.complete"}, {"type": "lifespan.shutdown.complete"}],
        )


class ServingFailureTest(ServerFixture):
    """A start that fails while the application or its port is prepared."""

    def start(self, module, *arguments, **environment):
        inherited = {k: v for k, v in os.environ.items() if not k.startswith("NCI_SIP_")}
        package = Path(container_entry.__file__).parents[1]
        process = subprocess.run(  # noqa: S603 - this interpreter and fixed arguments
            [sys.executable, "-m", f"nci_sip_mcp.{module}", *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=inherited
            | {
                "PYTHONPATH": os.pathsep.join((str(package), str(self.settings.data_dir))),
                "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
                "NCI_SIP_TRANSPORT": "streamable-http",
                "NCI_SIP_HTTP_HOST": "127.0.0.1",
            }
            | environment,
        )
        self.assertEqual(process.returncode, 1)
        self.assertNotIn("Traceback", process.stderr)
        self.assertNotIn("private-factory-secret", process.stderr)
        return process.stderr

    def failure(self, stderr):
        found = [json.loads(line) for line in stderr.splitlines() if "startup_failed" in line]
        self.assertEqual(len(found), 1, stderr)
        return found[0]["event"], found[0]["asset"], found[0]["parameter"]

    def test_a_broken_login_factory_is_one_safe_diagnostic(self):
        (self.settings.data_dir / "deployment_login.py").write_text(
            "def make(settings):\n    raise KeyError('private-factory-secret')\n", encoding="utf-8"
        )
        for factory in ("no_such_module:make", "deployment_login:absent", "deployment_login:make"):
            settings = {
                "NCI_SIP_HTTP_AUTH_MODE": "required",
                "NCI_SIP_HTTP_AUTH_FACTORY": factory,
            }
            with self.subTest(factory=factory):
                self.assertEqual(
                    self.failure(self.start("container_entry", **settings)),
                    ("container_startup_failed", "server", "NCI_SIP_HTTP_AUTH_FACTORY"),
                )
                self.assertIn("NCI_SIP_HTTP_AUTH_FACTORY", self.start("cli", "serve", **settings))

    def serve_with(self, change, environment, *, pass_fds=()):
        """Run the container entry with the real Uvicorn after the statements of `change`."""
        script = (
            f"import socket, uvicorn\n{change}"
            "from nci_sip_mcp.container_entry import main\n"
            "raise SystemExit(main())\n"
        )
        inherited = {k: v for k, v in os.environ.items() if not k.startswith("NCI_SIP_")}
        return subprocess.run(  # noqa: S603 - this interpreter and fixed arguments
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            pass_fds=pass_fds,
            env=inherited
            | {
                "PYTHONPATH": str(Path(container_entry.__file__).parents[1]),
                "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
                "NCI_SIP_TRANSPORT": "streamable-http",
                "NCI_SIP_HTTP_HOST": "127.0.0.1",
            }
            | environment,
        )

    def test_an_error_that_ends_serving_after_a_good_start_is_no_startup_failure(self):
        failing_loop = (
            "async def fail(self):\n"
            "    raise RuntimeError('serving broke')\n"
            "uvicorn.Server.main_loop = fail\n"
            # Where Uvicorn binds the port itself, it takes a free one.
            "run = uvicorn.run\n"
            "uvicorn.run = lambda app, **options: run(app, **options | {'port': 0})\n"
        )
        with socket.create_server(("127.0.0.1", 0)) as listener:
            inherited = {
                "NCI_SIP_HTTP_PORT": str(listener.getsockname()[1]),
                "NCI_SIP_HTTP_FD": str(listener.fileno()),
            }
            for name, environment, pass_fds in (
                ("own port", {}, ()),
                ("inherited listener", inherited, (listener.fileno(),)),
            ):
                with self.subTest(name):
                    ended = self.serve_with(failing_loop, environment, pass_fds=pass_fds)
                    self.assertNotIn("container_startup_failed", ended.stderr)
                    self.assertIn("Traceback", ended.stderr)
                    self.assertIn("RuntimeError: serving broke", ended.stderr)
                    self.assertEqual(ended.returncode, 1)

    def test_an_inherited_listener_that_never_starts_is_a_failed_start(self):
        never_started = (
            "async def give_up(self, sockets=None):\n"
            "    self.should_exit = True\n"
            "uvicorn.Server.startup = give_up\n"
        )
        with socket.create_server(("127.0.0.1", 0)) as listener:
            environment = {
                "NCI_SIP_HTTP_PORT": str(listener.getsockname()[1]),
                "NCI_SIP_HTTP_FD": str(listener.fileno()),
            }
            ended = self.serve_with(never_started, environment, pass_fds=(listener.fileno(),))
        self.assertEqual(self.failure(ended.stderr)[:2], ("container_startup_failed", "server"))
        self.assertNotIn("Traceback", ended.stderr)
        self.assertEqual(ended.returncode, 1)

    def refused_address(self, host, port):
        """The setting named first by the container diagnostic and by the CLI message."""
        settings = {"NCI_SIP_HTTP_HOST": host, "NCI_SIP_HTTP_PORT": str(port)}
        failure = self.failure(self.start("container_entry", **settings))
        self.assertEqual(failure[:2], ("container_startup_failed", "server"))
        message = self.start("cli", "serve", **settings)
        named = re.search(r"NCI_SIP_[A-Z_]+", message)
        self.assertIsNotNone(named, message)
        return failure[2], named.group()

    def test_a_host_that_is_no_address_of_this_machine_names_the_host_setting(self):
        # An address reserved for documentation, so no interface carries it.
        self.assertEqual(
            self.refused_address("192.0.2.1", 8000),
            ("NCI_SIP_HTTP_HOST", "NCI_SIP_HTTP_HOST"),
        )

    def test_a_port_busy_on_the_second_address_of_a_host_names_the_port_setting(self):
        with socket.create_server(("127.0.0.1", 0)) as busy:
            port = busy.getsockname()[1]
            # The name has a free address first and a busy one second, on every machine.
            two_addresses = (
                "entry = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '')\n"
                "socket.getaddrinfo = lambda *_args, **_options: "
                f"[(*entry, ('127.0.0.1', 0)), (*entry, ('127.0.0.1', {port}))]\n"
            )
            environment = {"NCI_SIP_HTTP_HOST": "localhost", "NCI_SIP_HTTP_PORT": str(port)}
            ended = self.serve_with(two_addresses, environment)
        self.assertEqual(
            self.failure(ended.stderr), ("container_startup_failed", "server", "NCI_SIP_HTTP_PORT")
        )
        self.assertEqual(ended.returncode, 1)

    def test_a_missing_address_is_not_blamed_while_another_can_listen(self):
        # Uvicorn passes over the missing address and listens at the other one; then the
        # application itself refuses to start.
        unrelated = (
            "entry = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '')\n"
            "socket.getaddrinfo = lambda *_args, **_options: "
            "[(*entry, ('192.0.2.1', 0)), (*entry, ('127.0.0.1', 0))]\n"
            "async def give_up(self, sockets=None):\n"
            "    self.should_exit = True\n"
            "uvicorn.Server.startup = give_up\n"
        )
        ended = self.serve_with(unrelated, {"NCI_SIP_HTTP_HOST": "localhost"})
        self.assertNotIn("NCI_SIP_HTTP_HOST", ended.stderr)
        self.assertNotIn("NCI_SIP_HTTP_PORT", ended.stderr)
        self.assertNotIn(ended.returncode, (0, 1))

    def test_a_port_in_use_names_the_setting(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            settings = {"NCI_SIP_HTTP_PORT": str(listener.getsockname()[1])}
            self.assertEqual(
                self.failure(self.start("container_entry", **settings)),
                ("container_startup_failed", "server", "NCI_SIP_HTTP_PORT"),
            )
            self.assertIn("NCI_SIP_HTTP_PORT", self.start("cli", "serve", **settings))
