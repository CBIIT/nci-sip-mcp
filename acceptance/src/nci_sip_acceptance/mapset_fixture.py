"""Craft the default-window short-page response without altering the OP-E25 recordings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nci_sip_acceptance.spec import defaults

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def default_page(
    recorded: Callable[[str], Mapping[str, object]],
) -> dict[str, dict[str, object]]:
    """Use both consecutive recordings so a smaller window changes the returned entries."""
    source = recorded("recorded/evs/mapset-chebi-page-1.json")
    later = recorded("recorded/evs/mapset-chebi-page-2.json")
    size: object = defaults("list_mapset_entries").get("limit")
    if type(size) is not int or size < 1:
        raise ValueError("list_mapset_entries requires a positive integer default limit")
    request = _object(source.get("request"), "request")
    params = _object(request.get("params"), "request.params")
    response = _object(source.get("response"), "response")
    body, first_rows = _entries(response)
    _, following_rows = _entries(_object(later.get("response"), "response"))
    parameters = _object(body.get("parameters"), "response.body.parameters")
    rows = first_rows + following_rows
    page = body | {"parameters": parameters | {"pageSize": size}, "maps": rows, "total": len(rows)}
    return {
        "crafted/OP-E25/mapset-chebi-default-window.json": {
            "kind": "crafted",
            "requirement": "X-20",
            "request": request | {"params": params | {"pageSize": [str(size)]}},
            "response": response | {"body": page},
        }
    }


def _object(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError(f"Recorded mapset {field} must be a JSON object")
    return dict(value)


def _entries(response: Mapping[str, object]) -> tuple[dict[str, object], list[object]]:
    body = _object(response.get("body"), "response.body")
    rows = body.get("maps")
    if not isinstance(rows, list):
        raise ValueError("Recorded mapset response.body.maps must be a list")
    return body, rows
