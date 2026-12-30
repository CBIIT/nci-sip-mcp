"""Loopback-only test adapter for the acceptance suite's synthetic authority contract.

Not a deployment entry point or production verifier. Each run owns fresh random tokens,
and all NCI content must come from the suite's fixture upstreams.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic_ns, time
from typing import TYPE_CHECKING

import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from uvicorn.config import STARTUP_FAILURE

from nci_sip_mcp.config import Settings
from nci_sip_mcp.http_auth import HTTPAuthIntegration
from nci_sip_mcp.permissions import Authority, Principal
from nci_sip_mcp.transport import create_http_app

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.types import Message, Receive, Scope, Send


class FixturePolicy:
    def __init__(self, path: Path, resource: str) -> None:
        self.path, self.resource = path, resource

    def read(self) -> dict:
        return json.loads(self.path.read_text())

    async def verify_token(self, token: str) -> AccessToken | None:
        actors = {value: actor for actor, value in self.read()["tokens"].items()}
        actor = actors.get(token)
        if actor is None:
            return None
        return AccessToken(
            token=token,
            client_id="fixture-client",
            subject=actor,
            claims={"iss": "https://fixture.invalid"},
            scopes=["mcp"],
            resource=self.resource,
            expires_at=int(time()) + 300,
        )

    async def resolve(self) -> Authority | None:
        token = get_access_token()
        if token is None:
            return None
        policy = self.read()["policies"].get(token.subject)
        if policy is None:
            return None
        return Authority(
            Principal("https://fixture.invalid", token.subject or "", client=token.client_id),
            frozenset(policy["capabilities"]),
            "fixture-policy",
            policy["expires_at"],
        )


def integration(settings: Settings) -> HTTPAuthIntegration:
    if settings.upstream_mode != "fixture":
        raise RuntimeError("This test adapter requires fixture upstreams")
    resource = f"http://127.0.0.1:{settings.http_port}/mcp"
    policy = FixturePolicy(Path(os.environ["NCI_SIP_TEST_AUTHORITY_FILE"]), resource)
    auth = AuthSettings.model_validate(
        {
            "issuer_url": "https://fixture.invalid",
            "resource_server_url": resource,
            "required_scopes": ["mcp"],
            "validate_token_resource": True,
        }
    )
    return HTTPAuthIntegration(auth, policy, policy.resolve)


def publish_port(path: Path, port: int) -> None:
    """Expose one complete port record, readable only by the harness's owner."""
    with NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(str(port))
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _startup_stage(stage: str, **fields: int) -> None:
    record = {"secured_fixture_startup": stage, "ns": monotonic_ns(), **fields}
    sys.stderr.write(json.dumps(record) + "\n")
    sys.stderr.flush()


@contextmanager
def _startup_syscall(stage: str) -> Iterator[None]:
    try:
        yield
    except OSError as error:
        if error.errno is not None:
            _startup_stage(stage, errno=error.errno)
        raise SystemExit(STARTUP_FAILURE) from None


def serve(listener: socket.socket) -> None:
    settings = Settings.from_env()
    with _startup_syscall("socket-address-error"):
        port = listener.getsockname()[1]
    settings = replace(
        settings,
        http_host="127.0.0.1",
        http_port=port,
        http_auth_mode="required",
        http_auth_factory="permissions_fixture:integration",
        # This single-process adapter talks only to suite fixtures, never live services.
        evs_starts_per_second=4,
        cadsr_starts_per_second=4,
        ssis_starts_per_second=4,
    )
    _startup_stage("settings-loaded")
    app = create_http_app(settings)
    _startup_stage("application-created")

    async def publish_after_startup(scope: Scope, receive: Receive, send: Send) -> None:
        async def send_lifespan(message: Message) -> None:
            if message["type"] == "lifespan.startup.complete":
                # Uvicorn starts serving only after this message reaches it.
                with _startup_syscall("publish-error"):
                    path = Path(os.environ["NCI_SIP_TEST_HTTP_ENDPOINT_FILE"])
                    publish_port(path, settings.http_port)
            await send(message)

        await app(scope, receive, send_lifespan if scope["type"] == "lifespan" else send)

    config = uvicorn.Config(
        publish_after_startup,
        host="127.0.0.1",
        port=settings.http_port,
        lifespan="on",
        log_config=None,
        access_log=False,
        proxy_headers=False,
    )
    # Server.run bypasses uvicorn.run's guard for an in-process application.
    if config.workers > 1:
        _startup_stage("workers-refused")
        raise SystemExit(STARTUP_FAILURE)
    # Own the endpoint before publishing it, including on Linux with SO_REUSEADDR peers.
    with _startup_syscall("listen-error"):
        listener.listen(config.backlog)
    _startup_stage("listening")
    server = uvicorn.Server(config)
    # Keep uvicorn.run's graceful SIGINT exit when supplying the retained socket.
    with suppress(KeyboardInterrupt):
        server.run(sockets=[listener])
    if not server.started:
        raise SystemExit(STARTUP_FAILURE)


def main() -> None:
    _startup_stage("adapter-entered")
    with _startup_syscall("socket-error"):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with listener:
        with _startup_syscall("bind-error"):
            listener.bind(("127.0.0.1", 0))
        serve(listener)


if __name__ == "__main__":
    main()
