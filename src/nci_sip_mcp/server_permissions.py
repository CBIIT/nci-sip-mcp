"""MCP surface selection using the same authority as the shared producers."""

import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import Any

# Server construction loads this SDK adapter; the CLI import does not.
from mcp.shared.exceptions import MCPError  # noqa: TID253
from mcp.types import CallToolResult, TextContent  # noqa: TID253

from .audit import compact, emit
from .caching import private_cache_hint
from .errors import PlatformError, correlated, current_correlation_id, serialise
from .permissions import (
    Authority,
    AuthorityResolver,
    authority_scope,
    deny,
    permits,
    permits_discovery,
    require_current,
)
from .registry import SPECS, servable_prompts
from .server_targets import CALL_TOOL, SEARCH_TOOL, ToolTargets

logger = logging.getLogger(__name__)

# The JSON-RPC number of a refused prompt, resource or listing. MCP leaves -32000 to -32019 to
# implementations. The SDK numbers its own errors from -32000 up (-32001 is its request timeout),
# and earlier protocol versions retired -32002, so this one is taken from the middle of the band.
# Clients see it: change it only with an owner decision.
REFUSED = -32010


def authorization(
    profile: str,
    resolver: AuthorityResolver | None,
    session_state: Callable[[Any], dict[str, Any] | None],
    targets: ToolTargets,
) -> Callable[..., Any]:
    """Resolve fresh trusted authority per request, never from MCP arguments or metadata."""

    specs = [spec for spec in SPECS if spec.visible_in(profile)]

    async def authorize(ctx: Any, call_next: Callable[[Any], Awaitable[Any]]) -> Any:
        try:
            authority = await resolver() if resolver else None
        except Exception as exc:  # noqa: BLE001 - deployment code; its text must not escape
            # Denying is right; the type alone tells an operator the backend is down.
            emit(logger, logging.WARNING, "policy_unavailable", errorType=type(exc).__name__)
            authority = None
        correlation = current_correlation_id() or (ctx.meta or {}).get("correlationId")
        # Resource producers bind their IDs inside the registry audit, not the SDK scope.
        with authority_scope(authority), _authorized_correlation(ctx.method, correlation):
            try:
                current = require_current()
                _session_owner(session_state(ctx), current)
                _check_target(ctx, specs, targets)
                result = await call_next(ctx)
                return _filter_result(ctx.method, result, specs)
            except PlatformError as exc:
                with correlated(current_correlation_id() or correlation):
                    return _refusal(ctx.method, exc)

    return authorize


def _authorized_correlation(method: str, correlation: object):
    return nullcontext() if method == "resources/read" else correlated(correlation)


def _session_owner(state: dict[str, Any] | None, authority: Authority) -> None:
    # The SDK binds issuer/subject/client when supplied, but does not include tenant.
    # Bind the complete verified identity before accessing this replica's release pin.
    if state is None:
        return
    owner = state.setdefault("nci_si_principal", authority.principal)
    if owner != authority.principal:
        deny()


def _prompt_permitted(name: str, specs: list[Any]) -> bool:
    available = {spec.name for spec in specs if spec.name and permits_discovery(spec.operation)}
    return name in servable_prompts(available)


def _resource_permitted(uri: str, specs: list[Any]) -> bool:
    return any(
        spec.uri and matches_resource(spec.uri, uri) and permits(spec.operation) for spec in specs
    )


def matches_resource(template: str, uri: str) -> bool:
    pattern = re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template))
    return re.fullmatch(pattern, uri) is not None


def _check_target(ctx: Any, specs: list[Any], targets: ToolTargets) -> None:
    params = ctx.params or {}

    def permits_target(key: str, permitted: Callable[[str, list[Any]], bool]) -> bool:
        target = params.get(key)
        return isinstance(target, str) and permitted(target, specs)

    def permits_tool() -> bool:
        if targets.is_search(params):
            return permits(SEARCH_TOOL)
        if targets.compact:
            if params.get("name") != CALL_TOOL or not permits(CALL_TOOL):
                return False
            if not isinstance(targets.dispatched_name(params), str):
                return True  # Leave malformed wrapper inputs to strict validation.
        spec = targets.resolve(params)
        return spec is not None and permits(spec.operation)

    checks = {
        "tools/call": permits_tool,
        "resources/read": lambda: permits_target("uri", _resource_permitted),
        "prompts/get": lambda: not targets.compact and permits_target("name", _prompt_permitted),
    }
    if ctx.method in checks and not checks[ctx.method]():
        deny()


def _filter_result(method: str, result: Any, specs: list[Any]) -> Any:
    if result is None:
        return result
    filters = {
        "tools/list": ("tools", lambda row: permits_discovery(row["name"])),
        "prompts/list": ("prompts", lambda row: _prompt_permitted(row["name"], specs)),
        "resources/list": ("resources", lambda row: _resource_permitted(row["uri"], specs)),
        "resources/templates/list": (
            "resourceTemplates",
            lambda row: _resource_permitted(row["uriTemplate"], specs),
        ),
    }
    if method in filters:
        key, allowed = filters[method]
        result = {**result, key: list(filter(allowed, result[key]))}
    if method == "tools/call":
        return {**result, "_meta": {**result.get("_meta", {}), **private_cache_hint()}}
    if method in filters or method in {"resources/read", "server/discover"}:
        return {**result, **private_cache_hint()}
    return result


def _refusal(method: str, error: PlatformError) -> Any:
    result = serialise(error)
    if method == "tools/call":
        return CallToolResult(
            is_error=True,
            structured_content=result,
            content=[TextContent(type="text", text=compact(result))],
            _meta=private_cache_hint(),
        ).model_dump(by_alias=True, exclude_none=True)
    raise MCPError(REFUSED, error.message, result)
