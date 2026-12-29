"""HTTP serving over the same MCP adapter, with server-local session ownership."""

from __future__ import annotations

import errno
import inspect
import json
import logging
import re
import socket
import sys
from contextlib import contextmanager, suppress
from functools import partial
from http import HTTPStatus
from itertools import islice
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
    IndexEvaluationError,
    IndexSearchModesError,
    IndexStateError,
    IndexStorageError,
    NoActiveIndexError,
)
from .permissions import AuthorityResolver
from .server import create_mcp

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from mcp.server.auth.middleware.bearer_auth import AuthorizationContext
    from mcp.server.auth.provider import AccessToken, TokenVerifier
    from mcp.server.auth.settings import AuthSettings
    from mcp.server.streamable_http import StreamableHTTPServerTransport
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
# After SIGTERM, running requests have this long before they are cancelled; no request timeout.
# The thread of a call can hold the process longer, up to the call deadline, so the orchestrator's
# termination grace period must be longer than that deadline.
GRACEFUL_SHUTDOWN_SECONDS = 20
# How long one thread may run before Python lets another. With 5 ms, its default, the thread that
# serves /health waited up to 3.1 s behind 12 calls with 8.6 MB answers; with this and the audit
# summary made in the worker, 1.6 s. Re-measure /health and small calls before changing it.
THREAD_TURN_SECONDS = 0.001

# Reclaim inactive SDK sessions; the interval is unmeasured. Re-measure client idle
# durations and session retention before changing it.
SESSION_IDLE_TIMEOUT_SECONDS = 1800
# Bound each server's session state; the capacity is unmeasured. Re-measure concurrent
# session counts and per-session memory before changing it.
MAX_HTTP_SESSIONS = 10_000
# Two clients plus a reconnect each. Reassess concurrent opens and idle retention per
# verified principal before changing this policy, not a measured client maximum.
MAX_HTTP_SESSIONS_PER_PRINCIPAL = 4
# The body is parsed whole on the thread that serves all requests, before any argument check, and
# nesting multiplies the entries that one list may have. An entry is an
# opening bracket or a comma outside text. The largest call the input schemas allow has under 2,000.
# Re-measure the health check during such a request before raising it.
MAX_REQUEST_ENTRIES = 10_000
# Text up to the next bracket or comma outside a string: one match for each entry. The possessive
# parts and the match at the end of the body keep the scan linear for malformed JSON too.
_ENTRY = re.compile(
    rb'(?:[^{\[,"]|"[^"\\]*+(?:\\.[^"\\]*+)*+(?:"|\\?\Z))*+(?:([{\[,])|\Z)', re.DOTALL
)
# A stateful session keeps the client data of its initialize request until it ends. The size leaves
# room for an icon embedded in clientInfo. Small entries cost over 20 times their size in memory, so
# their number has its own bound. Both are server policy, not measured client maxima; re-measure
# memory per session before raising them.
MAX_INITIALIZE_BYTES = 65_536
MAX_INITIALIZE_ENTRIES = 256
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
        refusal = JSONResponse(_in_use(request_id), status_code=400)
        if request_id == self._get_stream:
            await self._refuse_reserved(refusal, scope, receive, send)
        elif key in self._running:
            await refusal(scope, receive, send)
        else:
            await self._run(key, self.app(scope, replayed, send))

    async def _refuse_reserved(
        self, refusal: ASGIApp, scope: Scope, receive: Receive, send: Send
    ) -> None:
        """Refuse a reserved id, but only to the owner of the session.

        The SDK alone knows the owner. It gets an empty body, which it refuses with 400 after it
        has checked the owner and the headers, so nothing reaches the session.
        """
        checked = False

        async def report(message: Message) -> None:
            nonlocal checked
            if message["type"] == "http.response.start":
                checked = message["status"] == HTTPStatus.BAD_REQUEST
            if not checked:
                await send(message)

        await self.app(scope, _replay(b"", receive), report)
        if checked:
            await refusal(scope, receive, send)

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
    subject = json.dumps([token.subject, (token.claims or {}).get("tenant")])
    bound = token.model_copy(update={"subject": subject})
    return {**scope, "user": AuthenticatedUser(bound)}, principal_components(bound)


class _TextTenantVerifier:
    """Refuse a verified token whose tenant is not text.

    Another type could compare equal to a different tenant once it is written as text.
    """

    def __init__(self, verifier: TokenVerifier) -> None:
        self.verifier = verifier

    async def verify_token(self, token: str) -> AccessToken | None:
        verified = await self.verifier.verify_token(token)
        if verified is None:
            return None
        tenant = (verified.claims or {}).get("tenant")
        return verified if tenant is None or isinstance(tenant, str) else None


def _owner_verifier(
    settings: Settings, verifier: TokenVerifier | None, resolver: AuthorityResolver | None
) -> TokenVerifier | None:
    if verifier is not None:
        return _TextTenantVerifier(verifier)
    if settings.http_sessions == "stateful" and resolver is not None:
        raise ValueError(
            "Stateful HTTP sessions with a caller policy need a token verifier; without one, "
            "every caller could use every session"
        )
    return None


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


class EntryLimit:
    """Refuse UTF-16, UTF-32 and too many entries before the SDK parses a request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        from starlette.responses import PlainTextResponse

        # The enclosing SDK limit delivers the whole body, already bounded, in one message.
        message = await receive()
        body = message.get("body", b"")
        refusal = None
        # JSON in UTF-16 or UTF-32 always holds a zero byte, and valid UTF-8 JSON never does.
        if b"\0" in body:
            refusal = PlainTextResponse("Request body must be UTF-8", status_code=400)
        elif _has_too_many_entries(body):
            refusal = PlainTextResponse("Request has too many entries", status_code=413)
        if refusal:
            await refusal(scope, receive, send)
            return
        await self.app(scope, _first(message, receive), send)


class InitializeLimit:
    """Refuse a large initialize request, whose client data the SDK keeps with the session."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        from starlette.responses import PlainTextResponse

        # The enclosing SDK limit delivers the whole body, already bounded, in one message.
        message = await receive()
        body = message.get("body", b"")
        if _may_be_large(body) and _is_large_initialize(body):
            refusal = PlainTextResponse("Initialize request too large", status_code=413)
            await refusal(scope, receive, send)
            return
        await self.app(scope, _first(message, receive), send)


def _most_entries(body: bytes) -> int:
    """Each entry follows one of these characters; text can hold them too."""
    return sum(body.count(mark) for mark in (b"{", b"[", b","))


def _has_too_many_entries(body: bytes) -> bool:
    # The scan takes about six times as long as this count, so only a body that needs it pays.
    if _most_entries(body) <= MAX_REQUEST_ENTRIES:
        return False
    beyond = next(islice(_ENTRY.finditer(body), MAX_REQUEST_ENTRIES, None), None)
    return bool(beyond and beyond[1])


def _may_be_large(body: bytes) -> bool:
    """Spare ordinary requests the parsing."""
    return len(body) > MAX_INITIALIZE_BYTES or _most_entries(body) > MAX_INITIALIZE_ENTRIES


def _is_large_initialize(body: bytes) -> bool:
    import pydantic_core

    try:
        message = pydantic_core.from_json(body)
    except ValueError:
        return False
    if not isinstance(message, dict) or message.get("method") != "initialize":
        return False
    return len(body) > MAX_INITIALIZE_BYTES or _entry_count(message) > MAX_INITIALIZE_ENTRIES


def _entry_count(message: object) -> int:
    count, waiting = 0, [message]
    while waiting:
        value = waiting.pop()
        if isinstance(value, dict | list):
            count += len(value)
            waiting.extend(value.values() if isinstance(value, dict) else value)
    return count


def _first(message: Message, receive: Receive) -> Receive:
    waiting = [message]

    async def replay() -> Message:
        return waiting.pop() if waiting else await receive()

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
        context.index.verify_active(context.embedding_provider, require_search_modes=require_index)
    except IndexSearchModesError as exc:
        return type(exc).__name__  # The log names it; the public answer stays status-only.
    except (
        IndexStorageError,
        IndexCompatibilityError,
        IndexEvaluationError,
        IndexStateError,
        NoActiveIndexError,
        IndexCapabilityError,
        PlatformError,
    ) as exc:
        return "PlatformError" if isinstance(exc, IndexCapabilityError) else type(exc).__name__
    return None


def _limit_session_opens(manager: Any) -> None:
    """Extend only this manager's admission, under the SDK's existing creation lock."""
    # Guard these private SDK interfaces at startup. The real-SDK session tests also
    # exercise the lock, registration before the opening reply, and every removal path.
    try:
        lock = type(manager._session_creation_lock)
        owners = manager._session_owners
        admit: Callable[[AuthorizationContext | None], StreamableHTTPServerTransport | None] = (
            manager._admit_session
        )
    except AttributeError as exc:
        raise RuntimeError(f"Incompatible MCP {exc.name}") from None
    if not (hasattr(lock, "__aenter__") and hasattr(lock, "__aexit__")):
        raise RuntimeError("Incompatible MCP _session_creation_lock")
    if not isinstance(owners, dict):
        raise RuntimeError("Incompatible MCP _session_owners")
    try:
        inspect.signature(admit).bind(None)
    except TypeError, ValueError:
        raise RuntimeError("Incompatible MCP _admit_session") from None
    if inspect.iscoroutinefunction(admit):
        raise RuntimeError("Expected synchronous MCP _admit_session")

    def limited(requestor: AuthorizationContext | None) -> StreamableHTTPServerTransport | None:
        if requestor is not None:
            count = sum(owner == requestor for owner in owners.values())
            if count >= MAX_HTTP_SESSIONS_PER_PRINCIPAL:
                return None  # Same SDK 503 as the total cap. No second counter to release.
        return admit(requestor)

    manager._admit_session = limited


def _guard_requests(manager: Any, settings: Settings) -> None:
    # Inside the SDK's body limit, before its session handling.
    limited = manager.asgi_app
    if settings.http_sessions == "stateful":
        if settings.http_auth_mode == "required":
            _limit_session_opens(manager)
        limited.app = InitializeLimit(SessionRequestGuard(limited.app))
    limited.app = EntryLimit(limited.app)


def _require_served_rates(settings: Settings, context: Context) -> None:
    """A supplied context has clients of its own; their limits are the ones that count."""
    for name, rate, clients in (
        (
            "NCI_SIP_EVS_STARTS_PER_SECOND",
            settings.evs_starts_per_second,
            (context.evs.http, context.fhir),
        ),
        (
            "NCI_SIP_CADSR_STARTS_PER_SECOND",
            settings.cadsr_starts_per_second,
            (context.cadsr.http, context.cadsr.match_http, context.cadsr.export_http),
        ),
        (
            "NCI_SIP_SSIS_STARTS_PER_SECOND",
            settings.ssis_starts_per_second,
            (context.ssis.sparql_http,),
        ),
    ):
        starts = clients[0].starts
        if starts.limit != rate or any(client.starts is not starts for client in clients[1:]):
            raise ValueError(f"The supplied context's clients must share one {name} allowance")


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
        settings.validate_rates(required=True)
        auth = integration.auth
        token_verifier = integration.token_verifier
        authority_resolver = integration.authority_resolver
    token_verifier = _owner_verifier(settings, token_verifier, authority_resolver)
    context = context or Context(settings)
    if settings.http_auth_mode == "required":
        _require_served_rates(settings, context)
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
    _guard_requests(mcp.session_manager, settings)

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


class HTTPStartError(RuntimeError):
    """The server never answered a request, so an entry point reports a failed start."""


def _run_listener(app: Starlette, listener: socket.socket, options: _HTTPOptions) -> None:
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(app, log_config=UVICORN_LOG_CONFIG, **options))
    with suppress(KeyboardInterrupt):
        server.run(sockets=[listener])
    if not server.started:
        raise HTTPStartError("HTTP server failed to start")


def _probe_addresses(host: str, port: int) -> Iterator[OSError | None]:
    """Why each address of the host refuses a listener, None if it does not."""
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        yield exc
        return
    for family, _, _, _, address in addresses:
        try:
            socket.create_server(address, family=family).close()
            yield None
        except OSError as exc:
            yield exc


def _listen_errors(host: str, port: int) -> list[OSError]:
    """What stops Uvicorn: it passes over an address this machine lacks if it has another one."""
    probes = list(_probe_addresses(host, port))
    passed_over = errno.EADDRNOTAVAIL if None in probes else None
    return [error for error in probes if error and error.errno != passed_over]


def _require_free_address(settings: Settings) -> None:
    """Name the setting to change when Uvicorn gave up because it could not listen."""
    host = f"NCI_SIP_HTTP_HOST {settings.http_host}"
    port = f"NCI_SIP_HTTP_PORT {settings.http_port}"
    errors = _listen_errors(settings.http_host, settings.http_port)
    port_errors = [error for error in errors if error.errno in (errno.EADDRINUSE, errno.EACCES)]
    for error in port_errors or errors:
        named = f"{port} of {host}" if port_errors else f"{host} with {port}"
        raise HTTPStartError(f"Cannot listen at {named}: {error.strerror}") from error


@contextmanager
def _short_thread_turns() -> Iterator[None]:
    """Set the turns only in a process of our own server, not in one that embeds the app."""
    previous = sys.getswitchinterval()
    sys.setswitchinterval(THREAD_TURN_SECONDS)
    try:
        yield
    finally:
        sys.setswitchinterval(previous)


@contextmanager
def prepared_http(settings: Settings, context: Context) -> Iterator[Callable[[], None]]:
    """Prepare the application and any inherited listener; the caller then starts serving."""
    options = _HTTPOptions(
        host=settings.http_host,
        port=settings.http_port,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )
    with _short_thread_turns(), inherited_listener(settings) as listener:
        app = create_http_app(settings, context=context)
        if listener is None:
            yield partial(_run_address, app, settings, options)
        else:
            yield partial(_run_listener, app, listener, options)


def _run_address(app: Starlette, settings: Settings, options: _HTTPOptions) -> None:
    import uvicorn

    try:
        uvicorn.run(app, log_config=UVICORN_LOG_CONFIG, **options)
    except SystemExit:
        _require_free_address(settings)
        raise


def run_http(settings: Settings, context: Context) -> None:
    """One process owns its sessions; a supervisor can start independent replicas."""
    with prepared_http(settings, context) as serve:
        serve()
