"""Operator-installed SDK authentication and policy integration; no token cryptography."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from time import time
from typing import TYPE_CHECKING

# The HTTP transport loads this SDK adapter only when authentication is configured.
from mcp.server.auth.middleware.auth_context import get_access_token  # noqa: TID253
from mcp.server.auth.provider import AccessToken, TokenVerifier  # noqa: TID253
from mcp.server.auth.settings import AuthSettings  # noqa: TID253

from .permissions import Authority, AuthorityResolver, Principal

if TYPE_CHECKING:
    from .config import Settings


@dataclass(frozen=True)
class HTTPAuthIntegration:
    """Trusted deployment code supplies all three parts; none come from a request."""

    auth: AuthSettings
    token_verifier: TokenVerifier
    authority_resolver: AuthorityResolver


def configured_auth(settings: Settings) -> HTTPAuthIntegration:
    if not settings.http_auth_factory:
        raise ValueError(
            "NCI_SIP_HTTP_AUTH_FACTORY is not set; required HTTP authentication needs an "
            "installed integration factory"
        )
    module, name = settings.http_auth_factory.split(":")
    try:
        integration = getattr(import_module(module), name)(settings)
    except Exception as exc:  # noqa: BLE001 - deployment code; its text must not escape
        # Its message can hold a secret, so report the type alone.
        raise ValueError(
            f"NCI_SIP_HTTP_AUTH_FACTORY failed with {type(exc).__name__}. Check that the module "
            "is installed and that its factory works with these settings"
        ) from None
    if not isinstance(integration, HTTPAuthIntegration):
        raise ValueError(
            "NCI_SIP_HTTP_AUTH_FACTORY integration factory must return HTTPAuthIntegration"
        )
    _validate(integration)

    async def resolve() -> Authority | None:
        token = get_access_token()
        if token is None:
            return None
        authority = await integration.authority_resolver()
        if authority is None or authority.principal != _principal(token):
            return None
        return authority

    return HTTPAuthIntegration(integration.auth, _BoundVerifier(integration), resolve)


def _validate(integration: HTTPAuthIntegration) -> None:
    if not isinstance(integration.auth, AuthSettings):
        raise ValueError("NCI_SIP_HTTP_AUTH_FACTORY integration needs SDK AuthSettings")
    if not integration.auth.validate_token_resource or not integration.auth.resource_server_url:
        raise ValueError("NCI_SIP_HTTP_AUTH_FACTORY integration must enforce its resource audience")
    if not callable(getattr(integration.token_verifier, "verify_token", None)):
        raise ValueError("NCI_SIP_HTTP_AUTH_FACTORY integration needs a token verifier")
    if not callable(integration.authority_resolver):
        raise ValueError("NCI_SIP_HTTP_AUTH_FACTORY integration needs a caller policy resolver")


def _principal(token: AccessToken) -> Principal:
    claims = token.claims or {}
    return Principal(
        claims.get("iss", ""), token.subject or "", claims.get("tenant"), token.client_id
    )


class _BoundVerifier:
    """Require verified identity and finite expiry; SDK also enforces audience and scopes."""

    def __init__(self, integration: HTTPAuthIntegration) -> None:
        self.integration = integration

    async def verify_token(self, token: str) -> AccessToken | None:
        verified = await self.integration.token_verifier.verify_token(token)
        if verified is None:
            return None
        principal = _principal(verified)
        if principal.issuer != str(self.integration.auth.issuer_url):
            return None
        if not principal.subject or not principal.client or verified.expires_at is None:
            return None
        if verified.expires_at <= time():
            return None
        return verified
