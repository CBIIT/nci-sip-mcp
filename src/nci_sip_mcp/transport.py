"""HTTP serving over the same MCP adapter, with process-local session ownership."""

from __future__ import annotations

import json
import logging
from contextlib import suppress
from typing import TYPE_CHECKING, Any, TypedDict
from urllib.request import parse_http_list

from .audit import emit
from .config import Settings
from .context import Context
from .errors import PlatformError
from .http_listener import inherited_listener
from .index_errors import (
    IndexCapabilityError,
    IndexCompatibilityError,
    IndexStorageError,
    NoActiveIndexError,
)
from .permissions import AuthorityResolver
from .server import create_mcp

if TYPE_CHECKING:
    import socket
    from collections.abc import Awaitable

    from mcp.server.auth.provider import TokenVerifier
    from mcp.server.auth.settings import AuthSettings
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
# Match the deployment policy's SIGTERM drain window; this is not a request timeout.
# Coordinate changes with the orchestrator's termination grace period.
GRACEFUL_SHUTDOWN_SECONDS = 20

# Reclaim inactive SDK sessions; the interval is unmeasured. Re-measure client idle
# durations and session retention before changing it.
SESSION_IDLE_TIMEOUT_SECONDS = 1800
# Bound process-local session state; the capacity is unmeasured. Re-measure concurrent
# session counts and per-session memory before changing it.
MAX_HTTP_SESSIONS = 10_000
# Both launch paths keep the application's JSON diagnostic configuration.
UVICORN_LOG_CONFIG = None


class HTTPBoundary:
    """Protect all HTTP routes and record only the status of authentication refusals."""

    def __init__(
        self,
        app: ASGIApp,
        security: Any,
        protected: bool = False,
        required_scopes: tuple[str, ...] = (),
    ) -> None:
        from mcp.server.transport_security import TransportSecurityMiddleware

        self.app = app
        self.protected = protected
        self.required_scopes = required_scopes
        self.security = TransportSecurityMiddleware(security)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        from starlette.requests import Request

        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def report(message: Message) -> None:
            if message["type"] != "http.response.start":
                await send(message)
                return
            if self.protected:
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"
                ]
                message = {**message, "headers": [*headers, (b"cache-control", b"no-store")]}
            if _auth_refusal(message):
                message = {
                    **message,
                    "headers": [
                        _scope_challenge(header, self.required_scopes)
                        for header in message["headers"]
                    ],
                }
                emit(logger, logging.WARNING, "http_auth_rejected", status=message["status"])
            await send(message)

        if refused := await self.security.validate_request(Request(scope)):
            await refused(scope, receive, report)
            return
        await self.app(scope, receive, report)


class SessionRequestGuard:
    """Refuse a request id that is still in use in the session, and a token of another tenant.

    MCP requires a new id for every request of a session. A session belongs to one user, client
    and tenant; every token of that owner can use the session, cancel its requests and end it.
    """

    def __init__(self, app: ASGIApp) -> None:
        # Imported here so that a renamed SDK name stops the start, not a request.
        from mcp.server.streamable_http import GET_STREAM_KEY
        from mcp.shared.dispatcher import coerce_request_id
        from mcp.types.version import HANDSHAKE_PROTOCOL_VERSIONS

        self.app = app
        self._running: set[tuple[Any, ...]] = set()
        # A reserved id, never free for a request.
        self._get_stream = GET_STREAM_KEY
        # Later protocol versions have no sessions, whatever headers a request carries.
        self._with_sessions = (None, *HANDSHAKE_PROTOCOL_VERSIONS)
        self._sdk_id = coerce_request_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        from starlette.requests import ClientDisconnect, Request
        from starlette.responses import JSONResponse

        scope, owner = _with_tenant(scope)
        request = Request(scope, receive)
        session = self._session(request)
        if session is None:
            await self.app(scope, receive, send)
            return
        # The enclosing SDK limit has already bounded and buffered this body.
        try:
            body = await request.body()
        except ClientDisconnect:
            return  # Nobody is left to answer.
        request_id = _request_id(body)
        replayed = _replay(body, receive)
        if request_id is None:
            await self.app(scope, replayed, send)
            return
        # The owner is part of the key: nobody else can block the ids of this session.
        # 7, "7" and "07" count as the same id.
        key = (session, owner, str(self._sdk_id(request_id)))
        if key in self._running or request_id == self._get_stream:
            await JSONResponse(_in_use(request_id), status_code=400)(scope, receive, send)
            return
        await self._run(key, self.app(scope, replayed, send))

    def _session(self, request: Request) -> str | None:
        """The session that a message is sent to, if it is sent to one."""
        versions = self._with_sessions
        if request.method != "POST" or request.headers.get("mcp-protocol-version") not in versions:
            return None
        return request.headers.get("mcp-session-id")

    async def _run(self, key: tuple[Any, ...], request: Awaitable[None]) -> None:
        self._running.add(key)
        try:
            await request
        finally:
            self._running.discard(key)


def _with_tenant(scope: Scope) -> tuple[Scope, tuple[str | None, ...] | None]:
    """Make the tenant part of the session owner.

    The verified token that handlers and policy read stays unchanged.
    """
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import principal_components

    user = scope.get("user")
    if not isinstance(user, AuthenticatedUser):
        return scope, None
    token = user.access_token
    subject = json.dumps([token.subject, (token.claims or {}).get("tenant")], default=str)
    bound = token.model_copy(update={"subject": subject})
    return {**scope, "user": AuthenticatedUser(bound)}, principal_components(bound)


def _request_id(body: bytes) -> str | int | None:
    """The id of a request; None for any other message."""
    import pydantic_core
    from mcp.types import JSONRPCRequest, jsonrpc_message_adapter

    try:
        message = jsonrpc_message_adapter.validate_python(
            pydantic_core.from_json(body), by_name=False
        )
    except ValueError:
        return None
    return message.id if isinstance(message, JSONRPCRequest) else None


def _in_use(request_id: str | int) -> dict[str, object]:
    message = "Request id is already in use in this session. Use a new id for every request."
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32600, "message": message},
    }


def _replay(body: bytes, receive: Receive) -> Receive:
    sent = False

    async def replay() -> Any:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


def _auth_refusal(message: Message) -> bool:
    return message["status"] in (401, 403) and any(
        key.lower() == b"www-authenticate" for key, _ in message.get("headers", [])
    )


def _scope_challenge(header: tuple[bytes, bytes], scopes: tuple[str, ...]) -> tuple[bytes, bytes]:
    key, value = header
    scheme, _, parameters = value.partition(b" ")
    if key.lower() != b"www-authenticate" or scheme.lower() != b"bearer" or not scopes:
        return header
    # Parse only to detect an existing parameter; preserve all original challenge bytes.
    names = [
        part.partition("=")[0].strip().lower()
        for part in parse_http_list(parameters.decode("latin1"))
    ]
    if "scope" in names:
        return header
    return key, value + b', scope="' + " ".join(scopes).encode("ascii") + b'"'


def _readiness_error(context: Context, require_index: bool) -> str | None:
    try:
        if not require_index and context.index.get_active_manifest() is None:
            return None
        context.index.verify_active(context.embedding_provider)
    except (
        IndexStorageError,
        IndexCompatibilityError,
        NoActiveIndexError,
        IndexCapabilityError,
        PlatformError,
    ) as exc:
        return "PlatformError" if isinstance(exc, IndexCapabilityError) else type(exc).__name__
    return None


def create_http_app(
    settings: Settings,
    *,
    context: Context | None = None,
    auth: AuthSettings | None = None,
    token_verifier: TokenVerifier | None = None,
    authority_resolver: AuthorityResolver | None = None,
) -> Starlette:
    """Inject an approved auth provider here; the default accepts unauthenticated clients."""
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    if settings.http_auth_mode == "required":
        from .http_auth import configured_auth

        integration = configured_auth(settings)
        auth = integration.auth
        token_verifier = integration.token_verifier
        authority_resolver = integration.authority_resolver
    context = context or Context(settings)
    mcp = create_mcp(
        settings,
        context=context,
        auth=auth,
        token_verifier=token_verifier,
        authority_resolver=authority_resolver,
    )
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(settings.http_allowed_hosts),
        allowed_origins=list(settings.http_allowed_origins),
    )
    app = mcp.streamable_http_app(
        stateless_http=settings.http_sessions == "stateless",
        json_response=True,
        max_request_body_size=settings.http_max_request_bytes,
        transport_security=security,
        session_idle_timeout=SESSION_IDLE_TIMEOUT_SECONDS,
        max_sessions=MAX_HTTP_SESSIONS,
    )
    if settings.http_sessions == "stateful":
        # Inside the SDK's body limit, before its session handling.
        limited = mcp.session_manager.asgi_app
        limited.app = SessionRequestGuard(limited.app)

    async def health(request: Any) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    was_ready = True

    async def ready(request: Any) -> JSONResponse:
        nonlocal was_ready
        # SQLite can wait on a writer; health and MCP requests must remain responsive.
        error = await run_in_threadpool(_readiness_error, context, settings.http_require_index)
        # Keep the transition atomic on the event loop after the storage check.
        available = error is None
        if was_ready and not available:
            emit(logger, logging.WARNING, "http_not_ready", errorType=error)
        was_ready = available
        return JSONResponse(
            {"status": "ready" if available else "not_ready"},
            status_code=200 if available else 503,
        )

    app.routes.extend([Route("/health", health), Route("/ready", ready)])
    app.add_middleware(
        HTTPBoundary,
        security=security,
        protected=auth is not None or authority_resolver is not None,
        required_scopes=tuple(auth.required_scopes or ()) if auth else (),
    )
    return app


class _HTTPOptions(TypedDict):
    host: str
    port: int
    access_log: bool
    proxy_headers: bool
    timeout_graceful_shutdown: int


def _run_listener(app: Starlette, listener: socket.socket, options: _HTTPOptions) -> None:
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(app, log_config=UVICORN_LOG_CONFIG, **options))
    with suppress(KeyboardInterrupt):
        server.run(sockets=[listener])
    if not server.started:
        raise RuntimeError("HTTP server failed to start")


def run_http(settings: Settings, context: Context) -> None:
    """One process owns its sessions; a supervisor can start independent replicas."""
    import uvicorn

    options = _HTTPOptions(
        host=settings.http_host,
        port=settings.http_port,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )
    with inherited_listener(settings) as listener:
        app = create_http_app(settings, context=context)
        if listener is None:
            uvicorn.run(app, log_config=UVICORN_LOG_CONFIG, **options)
        else:
            _run_listener(app, listener, options)
