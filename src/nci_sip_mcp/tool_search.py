"""Bounded keyword discovery over the SDK schemas and authorized MCP registry entries."""

import re
from collections.abc import Mapping
from inspect import getdoc
from typing import Annotated, NotRequired, TypedDict

from .audit import compact
from .caching import select_cache_hint
from .context import Context
from .errors import InputValidationError, PlatformError
from .parameters import Described
from .permissions import permits_discovery, require
from .registry import ToolSpec
from .results import ClosedRecord, ErrorResult
from .server_targets import SEARCH_TOOL, ToolTargets
from .validation import ToolSearchDetail

# Keep queries short enough to be tool keywords, not documents. Reassess workload examples.
MAX_TOOL_SEARCH_QUERY = 128
# Return a small choice set; reassess how often useful matches rank below the cut.
MAX_TOOL_SEARCH_RESULTS = 5
# Excerpts distinguish targets without loading full descriptions; reassess distinctness.
MAX_TOOL_SEARCH_SUMMARY = 160
# One full schema pair must fit a bounded result; remeasure all served pairs as schemas grow.
MAX_TOOL_SEARCH_SCHEMA_BYTES = 64 * 1024

type ToolSchemas = tuple[dict[str, object], dict[str, object]]


class SearchIdentity(ClosedRecord, TypedDict):
    # Both rows are closed: an open summary row would accept one stray half of a schema pair.
    name: str
    title: str
    group: str


class SearchSummaryRow(SearchIdentity):
    summary: str
    summaryTruncated: NotRequired[bool]  # noqa: V107 - SDK result schema field


class SearchSchemaRow(SearchIdentity):
    inputSchema: dict[str, object]  # noqa: V107 - SDK result schema field
    outputSchema: dict[str, object]  # noqa: V107 - SDK result schema field


class SearchResult(TypedDict):
    results: list[SearchSummaryRow | SearchSchemaRow]
    truncated: bool


def validate_tool_query(query: str) -> str:
    if len(query) > MAX_TOOL_SEARCH_QUERY or not (trimmed := query.strip()):
        raise InputValidationError(
            f"Use 1 to {MAX_TOOL_SEARCH_QUERY} characters of tool search text.", "query"
        )
    return trimmed


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.casefold()))


def _rank(
    query: str, tokens: set[str], row: SearchIdentity, description: str
) -> tuple[int, int, str] | None:
    name = row["name"]
    if name.casefold() == query:
        return (0, 0, name)
    if name.casefold().startswith(query):
        return (1, 0, name)
    overlap = tokens & _words(f"{name} {row['title']} {row['group']} {description}")
    return (2, -len(overlap), name) if overlap else None


def _summary(row: SearchIdentity, description: str) -> SearchSummaryRow:
    excerpt = " ".join(description.split())
    summary: SearchSummaryRow = {**row, "summary": excerpt[:MAX_TOOL_SEARCH_SUMMARY]}
    if len(excerpt) > MAX_TOOL_SEARCH_SUMMARY:
        summary["summaryTruncated"] = True
    return summary


def _summaries(query: str, visible: Mapping[str, ToolSpec]) -> SearchResult:
    query = query.casefold()
    tokens = _words(query)
    ranked = []
    for name, spec in visible.items():
        row = _identity(name, spec)
        description = getdoc(spec.handler) or ""
        if (rank := _rank(query, tokens, row, description)) is not None:
            ranked.append((rank, _summary(row, description)))
    ranked.sort(key=lambda item: item[0])
    return {
        "results": [row for _, row in ranked[:MAX_TOOL_SEARCH_RESULTS]],
        "truncated": len(ranked) > MAX_TOOL_SEARCH_RESULTS,
    }


def _identity(name: str, spec: ToolSpec) -> SearchIdentity:
    return {"name": name, "title": spec.title or name, "group": spec.group}


def _schema(
    query: str, visible: Mapping[str, ToolSpec], schemas: Mapping[str, ToolSchemas]
) -> SearchResult:
    if (spec := visible.get(query)) is None:
        return {"results": [], "truncated": False}
    inputs, outputs = schemas[query]
    row: SearchSchemaRow = {
        **_identity(query, spec),
        "inputSchema": inputs,
        "outputSchema": outputs,
    }
    result: SearchResult = {"results": [row], "truncated": False}
    if len(compact(result).encode()) > MAX_TOOL_SEARCH_SCHEMA_BYTES:
        raise PlatformError(
            "bound_exceeded", "The complete tool schema is too large; use the typed tool catalogue."
        )
    return result


def search_spec(targets: ToolTargets, schemas: Mapping[str, ToolSchemas]) -> ToolSpec:
    def search_tools(
        context: Context,
        query: Annotated[
            str, Described("Keywords, or the exact canonical name for schema detail.")
        ],
        detail: Annotated[
            ToolSearchDetail, Described("Return summaries or one exact schema pair.")
        ] = "summary",
    ) -> dict[str, object]:
        """Find MCP targets by keyword or fetch an exact permitted tool schema."""

        require(SEARCH_TOOL)
        select_cache_hint(resolution=False, computed=True)
        visible = {
            name: spec for name, spec in targets.specs.items() if permits_discovery(spec.operation)
        }
        return dict(
            _schema(query.strip(), visible, schemas)
            if detail == "schema"
            else _summaries(query.strip(), visible)
        )

    return ToolSpec(
        search_tools,
        "discovery",
        SearchResult | ErrorResult,
        name=SEARCH_TOOL,
        title="Search MCP tools",
        deadline=False,
    )
