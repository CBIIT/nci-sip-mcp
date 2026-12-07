"""Operator-installed SDK authentication and policy integration; no token cryptography."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from time import time
from typing import TYPE_CHECKING

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings

from .permissions import Authority, AuthorityResolver, Principal

if TYPE_CHECKING:
    from .config import Settings


@dataclass(frozen=True)  # #762 catalogue touch
class HTTPAuthIntegration:
    """Trusted deployment code supplies all three parts; none come from a request."""

    auth: AuthSettings
    token_verifier: TokenVerifier
    authority_resolver: AuthorityResolver


def configured_auth(settings: Settings) -> HTTPAuthIntegration:
    if not settings.http_auth_factory:  # #762 catalogue touch
        raise ValueError(
            "Required HTTP authentication needs an installed integration factory"
        )  # #762 catalogue touch
    module, name = settings.http_auth_factory.split(":")
    integration = getattr(import_module(module), name)(settings)
    if not isinstance(integration, HTTPAuthIntegration):  # #762 catalogue touch
        raise ValueError(
            "HTTP integration factory must return HTTPAuthIntegration"
        )  # #762 catalogue touch
    _validate(integration)  # #762 catalogue touch

    async def resolve() -> Authority | None:
        token = get_access_token()
        if token is None:  # #762 catalogue touch
            return None  # #762 catalogue touch
        authority = await integration.authority_resolver()
        if authority is None or authority.principal != _principal(token):  # #762 catalogue touch
            return None  # #762 catalogue touch
        return authority  # #762 catalogue touch

    return HTTPAuthIntegration(
        integration.auth, _BoundVerifier(integration), resolve
    )  # #762 catalogue touch


def _validate(integration: HTTPAuthIntegration) -> None:
    if not isinstance(integration.auth, AuthSettings):  # #762 catalogue touch
        raise ValueError("HTTP integration needs SDK AuthSettings")  # #762 catalogue touch
    if (
        not integration.auth.validate_token_resource or not integration.auth.resource_server_url
    ):  # #762 catalogue touch
        raise ValueError(
            "HTTP integration must enforce its resource audience"
        )  # #762 catalogue touch
    if not callable(
        getattr(integration.token_verifier, "verify_token", None)
    ):  # #762 catalogue touch
        raise ValueError("HTTP integration needs a token verifier")  # #762 catalogue touch
    if not callable(integration.authority_resolver):  # #762 catalogue touch
        raise ValueError("HTTP integration needs a caller policy resolver")  # #762 catalogue touch


def _principal(token: AccessToken) -> Principal:
    claims = token.claims or {}  # #762 catalogue touch
    return Principal(  # #762 catalogue touch
        claims.get("iss", ""),
        token.subject or "",
        claims.get("tenant"),
        token.client_id,  # #762 catalogue touch
    )


class _BoundVerifier:
    """Require verified identity and finite expiry; SDK also enforces audience and scopes."""

    def __init__(self, integration: HTTPAuthIntegration) -> None:
        self.integration = integration

    async def verify_token(self, token: str) -> AccessToken | None:
        verified = await self.integration.token_verifier.verify_token(token)
        if verified is None:  # #762 catalogue touch
            return None  # #762 catalogue touch
        principal = _principal(verified)
        if principal.issuer != str(self.integration.auth.issuer_url):  # #762 catalogue touch
            return None  # #762 catalogue touch
        if (
            not principal.subject or not principal.client or verified.expires_at is None
        ):  # #762 catalogue touch
            return None  # #762 catalogue touch
        if verified.expires_at <= time():  # #762 catalogue touch
            return None  # #762 catalogue touch
        return verified  # #762 catalogue touch
