"""MCP surface selection using the same authority as the shared producers."""  # sweep

import logging  # sweep
import re  # sweep
from collections.abc import Awaitable, Callable  # sweep
from typing import Any  # sweep

from mcp.shared.exceptions import MCPError  # sweep
from mcp.types import CallToolResult, TextContent  # sweep

from .audit import compact, emit  # sweep
from .caching import cache_hint  # sweep
from .errors import PlatformError, correlated, current_correlation_id, serialise  # sweep
from .permissions import (  # sweep
    Authority,  # sweep
    AuthorityResolver,  # sweep
    PolicyUnavailableError,  # sweep
    authority_scope,  # sweep
    deny,  # sweep
    permits,  # sweep
    require_current,  # sweep
)  # sweep
from .registry import SPECS, servable_prompts  # sweep

logger = logging.getLogger(__name__)  # sweep


def authorization(  # sweep
    profile: str,  # sweep
    resolver: AuthorityResolver | None,  # sweep
    session_state: Callable[[Any], dict[str, Any] | None],  # sweep
) -> Callable[..., Any]:  # sweep
    """Resolve fresh trusted authority per request, never from MCP arguments or metadata."""

    specs = [spec for spec in SPECS if spec.visible_in(profile)]  # sweep

    async def authorize(ctx: Any, call_next: Callable[[Any], Awaitable[Any]]) -> Any:  # sweep
        try:  # sweep
            authority = await resolver() if resolver else None  # sweep
        except PolicyUnavailableError as exc:  # sweep
            # Denying is right; the type alone tells an operator the backend is down.
            emit(
                logger, logging.WARNING, "policy_unavailable", errorType=type(exc).__name__
            )  # sweep
            authority = None  # sweep
        with (  # sweep
            authority_scope(authority),  # sweep
            correlated(current_correlation_id() or (ctx.meta or {}).get("correlationId")),  # sweep
        ):  # sweep
            try:  # sweep
                current = require_current()  # sweep
                _session_owner(session_state(ctx), current)  # sweep
                _check_target(ctx, specs)  # sweep
                result = await call_next(ctx)  # sweep
                return _filter_result(ctx.method, result, specs)  # sweep
            except PlatformError as exc:  # sweep
                return _refusal(ctx.method, exc)  # sweep

    return authorize  # sweep


def _session_owner(state: dict[str, Any] | None, authority: Authority) -> None:  # sweep
    # The SDK binds issuer/subject/client when supplied, but does not include tenant.
    # Bind the complete verified identity before accessing this replica's release pin.
    if state is None:  # sweep
        return  # sweep
    owner = state.setdefault("nci_si_principal", authority.principal)  # sweep
    if owner != authority.principal:  # sweep
        deny()  # sweep


def _prompt_permitted(name: str, specs: list[Any]) -> bool:  # sweep
    available = {spec.name for spec in specs if spec.name and permits(spec.operation)}  # sweep
    return name in servable_prompts(available)  # sweep


def _resource_permitted(uri: str, specs: list[Any]) -> bool:  # sweep
    return any(
        spec.uri and _matches(spec.uri, uri) and permits(spec.operation) for spec in specs
    )  # sweep


def _matches(template: str, uri: str) -> bool:  # sweep
    pattern = re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template))  # sweep
    return re.fullmatch(pattern, uri) is not None  # sweep


def _check_target(ctx: Any, specs: list[Any]) -> None:  # sweep
    params = ctx.params or {}  # sweep
    checks = {  # sweep
        "tools/call": lambda: any(  # sweep
            spec.name == params.get("name") and permits(spec.operation)  # sweep
            for spec in specs  # sweep
            if spec.name  # sweep
        ),  # sweep
        "resources/read": lambda: _resource_permitted(params.get("uri", ""), specs),  # sweep
        "prompts/get": lambda: _prompt_permitted(params.get("name", ""), specs),  # sweep
    }  # sweep
    if ctx.method in checks and not checks[ctx.method]():  # sweep
        deny()  # sweep


def _filter_result(method: str, result: Any, specs: list[Any]) -> Any:  # sweep
    if result is None:  # sweep
        return result  # sweep
    filters = {  # sweep
        "tools/list": ("tools", lambda row: permits(row["name"])),  # sweep
        "prompts/list": ("prompts", lambda row: _prompt_permitted(row["name"], specs)),  # sweep
        "resources/list": (
            "resources",
            lambda row: _resource_permitted(row["uri"], specs),
        ),  # sweep
        "resources/templates/list": (  # sweep
            "resourceTemplates",  # sweep
            lambda row: _resource_permitted(row["uriTemplate"], specs),  # sweep
        ),  # sweep
    }  # sweep
    if method in filters:  # sweep
        key, allowed = filters[method]  # sweep
        result = {**result, key: list(filter(allowed, result[key]))}  # sweep
    if method == "tools/call":  # sweep
        return {**result, "_meta": {**result.get("_meta", {}), **cache_hint(error=True)}}  # sweep
    if method in filters or method in {"resources/read", "server/discover"}:  # sweep
        return {**result, **cache_hint(error=True)}  # sweep
    return result  # sweep


def _refusal(method: str, error: PlatformError) -> Any:  # sweep
    result = serialise(error)  # sweep
    if method == "tools/call":  # sweep
        return CallToolResult(  # sweep
            is_error=True,  # sweep
            structured_content=result,  # sweep
            content=[TextContent(type="text", text=compact(result))],  # sweep
            _meta=cache_hint(error=True),  # sweep
        ).model_dump(by_alias=True, exclude_none=True)  # sweep
    raise MCPError(-32001, error.message, result)  # sweep
