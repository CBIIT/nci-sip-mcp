"""Project EVS concept payloads as caller-visible records."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .context import Context
from .evs import (
    EVSResponseError,
    concept_path,
    normalize_concept,
    object_list,
    retired_search_matches,
    verify_concept_flags,
)
from .models import SearchHit, stage_fields, status_fields, upstream_origin, with_attribution
from .release import ReleaseContext
from .validation import ConceptInclude

_INDEX_RETIREMENT_WARNING = "Stored retirement status conflicts with the retired-only filter."


def _record(
    raw: dict[str, Any], provenance: Mapping[str, Any], *, warning: str | None = None
) -> dict[str, Any]:
    verify_concept_flags(raw)
    if not raw.get("code") or not raw.get("name"):
        raise EVSResponseError("EVS returned a concept without its code or name")
    provenance_fields = with_attribution(dict(provenance), raw, "evs")
    if provenance_fields["source"] != "evs_index":
        provenance_fields |= {"upstream": upstream_origin(raw)}
    result = {
        "code": raw["code"],
        "terminology": raw["terminology"],
        "name": raw["name"],
        "active": raw["active"],
        "provenance": _provenance(provenance_fields),
    }
    if raw.get("conceptStatus") not in (None, ""):
        result["status"] = raw["conceptStatus"]
    else:
        result |= status_fields(raw)
    result |= stage_fields(raw)
    if raw.get("leaf") is not None:
        result["leaf"] = raw["leaf"]
    if warning is not None:
        result["warning"] = warning
    return result


def _provenance(provenance: dict[str, Any]) -> dict[str, Any]:
    # The legacy walker names the direction of navigation. Public hierarchy
    # provenance names the assertion, which points from the child to its parent.
    kind = provenance.get("relationship", {}).get("kind")
    if kind in ("parent", "child"):
        return provenance | {"direction": "out" if kind == "parent" else "in"}
    return provenance


def project_concept(
    context: Context,
    release: ReleaseContext,
    raw: dict[str, Any],
    sections: list[ConceptInclude],
    *,
    source_uri: str | None = None,
    warning: str | None = None,
) -> dict[str, Any]:
    """Project retrieved concept content without changing the call's release selection."""
    uri = source_uri or context.evs.uri(concept_path(release.pinned_terminology, raw["code"]))
    concept = normalize_concept(raw, release_date=release.date, source="live_evs")
    result = _record(raw, concept.provenance(uri), warning=warning)
    return result | {section: _section(raw, section) for section in sections}


def _section(raw: dict[str, Any], section: str) -> list[Any]:
    if section == "semanticType":
        rows = object_list(raw, "properties")
        return [item["value"] for item in rows if item.get("code") == "P106"]
    return object_list(raw, section)


def indexed_search_hit(hit: SearchHit, status: str | None) -> Mapping[str, object]:
    if "terminology" not in hit.concept.raw:
        raise EVSResponseError("A stored EVS concept lacks its terminology")
    warnings = [
        warning
        for warning in (
            hit.concept.warning,
            _INDEX_RETIREMENT_WARNING
            if not retired_search_matches(hit.concept.raw, status, archive_statuses=True)
            else None,
        )
        if warning is not None
    ]
    concept = _record(
        hit.concept.raw,
        hit.concept.provenance(None),
        warning="; ".join(warnings) if warnings else None,
    )
    return {"concept": concept, "score": hit.score, "matchedOn": hit.matched_on}
