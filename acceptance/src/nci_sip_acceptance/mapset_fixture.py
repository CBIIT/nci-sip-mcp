"""Craft the default-window short-page response without altering the OP-E25 recordings."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from nci_sip_acceptance.spec import defaults

if TYPE_CHECKING:
    from collections.abc import Callable


def default_page(recorded: Callable[[str], dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Use recorded rows as the entire synthetic mapset at the requested default window."""
    source = recorded("recorded/evs/mapset-chebi-page-1.json")
    size = defaults("list_mapset_entries")["limit"]
    request = source["request"]
    request["params"]["pageSize"] = [str(size)]
    response = source["response"]
    body = response["body"]
    body["parameters"]["pageSize"] = size
    body["total"] = len(body["maps"])
    return {
        "crafted/OP-E25/mapset-chebi-default-window.json": {
            "kind": "crafted",
            "requirement": "X-20",
            "request": request,
            "response": response,
        }
    }
