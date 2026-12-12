"""Loopback-only test adapter for the acceptance suite's synthetic authority contract.

Not a deployment entry point or production verifier. Each run owns fresh random tokens,
and all NCI content must come from the suite's fixture upstreams.
"""

import json
import os
import socket
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings

from nci_sip_mcp.config import Settings
from nci_sip_mcp.http_auth import HTTPAuthIntegration
from nci_sip_mcp.permissions import Authority, Principal
from nci_sip_mcp.transport import create_http_app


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


def serve(listener: socket.socket) -> None:
    settings = replace(
        Settings.from_env(),
        http_host="127.0.0.1",
        http_port=listener.getsockname()[1],
        http_auth_mode="required",
        http_auth_factory="permissions_fixture:integration",
    )
    app = create_http_app(settings)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=settings.http_port,
        log_config=None,
        access_log=False,
        proxy_headers=False,
    )
    # Own the endpoint before publishing it, including on Linux with SO_REUSEADDR peers.
    listener.listen(config.backlog)
    publish_port(Path(os.environ["NCI_SIP_TEST_HTTP_ENDPOINT_FILE"]), settings.http_port)
    uvicorn.Server(config).run(sockets=[listener])


def main() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        serve(listener)


if __name__ == "__main__":
    main()
