"""The configured HTTP server does not trust caller-supplied forwarding headers."""

import asyncio
import os
import socket
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import patch

import httpx2
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from nci_sip_mcp.transport import run_http
from test_server import ServerFixture


class HTTPLaunchTest(ServerFixture):
    def test_inherited_launcher_interrupted_before_start_releases_its_copy(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            descriptor = os.dup(listener.fileno())
            settings = replace(
                self.settings, http_port=listener.getsockname()[1], http_fd=descriptor
            )
            with (
                patch("uvicorn.Server.run", side_effect=KeyboardInterrupt),
                self.assertRaisesRegex(RuntimeError, "^HTTP server failed to start$"),
            ):
                run_http(settings, self.context)
            with self.assertRaises(OSError):
                os.fstat(descriptor)
            self.assertEqual(listener.getsockname()[1], settings.http_port)

    def test_inherited_launcher_keeps_privacy_and_shutdown_policy(self):
        configs = []

        def serve(server, **_options):
            configs.append(server.config)
            server.started = True

        with socket.create_server(("127.0.0.1", 0)) as listener:
            settings = replace(
                self.settings,
                http_port=listener.getsockname()[1],
                http_fd=os.dup(listener.fileno()),
            )
            with patch("uvicorn.Server.run", serve):
                run_http(settings, self.context)
            self.assertEqual(
                (
                    configs[0].host,
                    configs[0].port,
                    configs[0].proxy_headers,
                    configs[0].access_log,
                    configs[0].log_config,
                    configs[0].timeout_graceful_shutdown,
                ),
                ("127.0.0.1", listener.getsockname()[1], False, False, None, 20),
            )

    def test_inherited_launcher_reports_lifespan_failure_and_releases_its_copy(self):
        def startup():
            raise RuntimeError("Application startup failed")

        @asynccontextmanager
        async def fails(_app):
            startup()
            yield

        with socket.create_server(("127.0.0.1", 0)) as listener:
            descriptor = os.dup(listener.fileno())
            settings = replace(
                self.settings, http_port=listener.getsockname()[1], http_fd=descriptor
            )
            with (
                patch(
                    "nci_sip_mcp.transport.create_http_app", return_value=Starlette(lifespan=fails)
                ),
                self.assertRaises(SystemExit) as failure,
            ):
                run_http(settings, self.context)
            self.assertEqual(failure.exception.code, 3)
            with self.assertRaises(OSError):
                os.fstat(descriptor)
            self.assertEqual(listener.getsockname()[1], settings.http_port)

    def test_http_launcher_keeps_explicit_privacy_and_shutdown_policy(self):
        configs = []

        turns = [sys.getswitchinterval()]

        def serve(app, **options):
            configs.append(uvicorn.Config(app, **options))
            turns.append(sys.getswitchinterval())

        with patch("uvicorn.run", serve):
            run_http(self.settings, self.context)
        # Short thread turns keep /health prompt while large answers are built.
        self.assertAlmostEqual(turns[1], 0.001)
        self.assertEqual(sys.getswitchinterval(), turns[0])
        self.assertIsNone(configs[0].log_config)
        self.assertEqual(
            (
                configs[0].host,
                configs[0].port,
                configs[0].proxy_headers,
                configs[0].access_log,
                configs[0].timeout_graceful_shutdown,
            ),
            ("127.0.0.1", 8000, False, False, 20),
        )

    def test_forwarded_headers_do_not_rewrite_client_identity_or_scheme(self):
        async def identity(request):
            return JSONResponse({"host": request.client.host, "scheme": request.url.scheme})

        async def request(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app, client=("127.0.0.1", 1234)),
                base_url="http://localhost:8000",
            ) as client:
                return await client.get(
                    "/", headers={"X-Forwarded-For": "203.0.113.8", "X-Forwarded-Proto": "https"}
                )

        def serve(app, **options):
            config = uvicorn.Config(app, **options)
            config.load()
            self.response = asyncio.run(request(config.loaded_app))

        app = Starlette(routes=[Route("/", identity)])
        with (
            patch("nci_sip_mcp.transport.create_http_app", return_value=app),
            patch("uvicorn.run", serve),
        ):
            run_http(self.settings, self.context)
        self.assertEqual(self.response.status_code, 200)
        self.assertEqual(self.response.json(), {"host": "127.0.0.1", "scheme": "http"})
