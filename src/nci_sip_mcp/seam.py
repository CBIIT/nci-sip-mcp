"""Cross-domain joins over independently identified upstream content."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, NoReturn

from . import cadsr_content, content
from . import cursor as cursors
from .bounds import Budget, budgeted, current_budget
from .caching import select_cache_hint
from .cadsr import EXPORT_FOLDER, export_state
from .context import Context
from .errors import InputValidationError, PlatformError
from .evs import concept_path, verify_maps
from .models import (
    attribution_of,
    live_provenance,
    release_ref,
    results_cut,
    utc_now_iso,
    with_attribution,
)
from .parameters import (
    RELEASE_DETAIL_GUIDANCE,
    Cursor,
    Described,
    NcitRelease,
    count_bound,
)
from .permissions import require, require_operation
from .release import ReleaseContext, resolve_evs_release, served_evs_release
from .release_selection import implicit_selection, select
from .results import (
    DerivationValueIdentity,
    PermissibleValue,
    PermissibleValueDerivation,
    ValueMeaning,
)
from .ssis import NCIT_GRAPH, STATUS_FIELDS, GraphIdentity, graph_roles, graph_statuses
from .validation import (
    ITEM_VERSION_FORM,
    MAX_DESCENDANT_CLOSURE_CONCEPTS,
    NCIT_CODE_FORM,
    REGISTRY_ID_FORM,
    RELEASE_FORM,
    CrossDomainTerminology,
    UnresolvedConceptReason,
    bounded,
    release_value,
    validate_identifier,
)

MAX_RESULTS = 1000
NCIT_NAMESPACE = "http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#"


def _malformed(section: str, surface: str = "ssis") -> NoReturn:
    raise PlatformError(
        "upstream_unavailable",
        f"The {surface} {section} is malformed. Ask the provider to correct it.",
        surface=surface,
    )


def _text(value: Any, field: str, surface: str = "ssis") -> str:
    if not isinstance(value, str) or not value.strip():
        _malformed(field, surface)
    return value


def _identifier(value: Any, pattern: str, field: str, surface: str = "ssis") -> str:
    value = _text(value, field, surface)
    if re.fullmatch(pattern, value) is None:
        _malformed(field, surface)
    return value


def _date(value: Any, surface: str) -> str:
    value = _text(value, "dataset date", surface)
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        try:
            # The recorded English month spelling assumes the server's C/English locale.
            return datetime.strptime(value, "%B %d, %Y").date().isoformat()
        except ValueError:
            _malformed("dataset date", surface)


def _selected(context: Context, release: str | None) -> ReleaseContext:
    selected = select(context, "ncit", release)
    if release is not None:
        # Explicit releases need a served identity too; no moving alias selects them.
        selected = served_evs_release(
            context.evs.get_terminologies(), "ncit", release, context.settings.release_channel
        )
    return selected


def _verify_graph_release(graphs: list[GraphIdentity], requested: str) -> None:
    ncit = next(row for row in graphs if row["graph"] == NCIT_GRAPH)
    if "version" not in ncit:
        raise PlatformError(
            "release_not_available",
            "Shared SI has no NCIt release identity. Ask the provider to publish it.",
            requested=requested,
            source=NCIT_GRAPH,
        )
    if ncit["version"] != requested:
        version = release_value(ncit["version"])
        if version is None:
            raise PlatformError(
                "release_mismatch",
                "Served release data is unavailable. Use resolve_release for the current EVS "
                "release, not the failed graph's release; ask the provider to check the graph.",
                requested=requested,
                source=NCIT_GRAPH,
                withheld=["served"],
            )
        raise PlatformError(
            "release_mismatch",
            "Shared SI has another NCIt release. Use its release or wait for a graph update.",
            requested=requested,
            served=[version],
            source=NCIT_GRAPH,
        )


def _graph_state(
    context: Context, release: str | None, expand: bool
) -> tuple[list[GraphIdentity], str | None]:
    if expand:
        requested = _selected(context, release).version
    elif release is not None:
        requested = select(context, "ncit", release).version
    else:
        requested = None
    graphs = context.ssis.get_graph_identities()
    if requested is not None:
        _verify_graph_release(graphs, requested)
    return graphs, requested


def _provenance(context: Context, graphs: list[GraphIdentity]) -> dict[str, Any]:
    ncit = next(row for row in graphs if row["graph"] == NCIT_GRAPH)
    release = (
        release_ref("ncit", ncit["version"], _date(ncit["date"], "ssis"))
        if "version" in ncit
        else None
    )
    base = live_provenance(
        release,
        "ssis_sparql",
        uri=context.ssis.sparql_http.url("/sparql"),
        upstream={"graphs": graphs},
    )
    return base | {
        "graphs": [dict(row) | {"date": _date(row["date"], "ssis")} for row in graphs],
        "registry": {"registry": "cadsr"},
    }


def _mixed_cache(*, unkeyed: bool = False) -> None:
    select_cache_hint(resolution=False, unpinned=True, implicit=unkeyed or implicit_selection())


def _identity(row: dict[str, str]) -> dict[str, str]:
    identifier = _identifier(row.get("id"), REGISTRY_ID_FORM, "data-element id")
    return {"publicId": identifier}


def _concept_code(uri: str) -> str:
    uri = _text(uri, "concept IRI")
    if not uri.startswith(NCIT_NAMESPACE):
        _malformed("concept IRI")
    return _identifier(uri.removeprefix(NCIT_NAMESPACE), NCIT_CODE_FORM, "concept code")


def _element_use(row: dict[str, str], provenance: dict[str, Any]) -> dict[str, Any]:
    identity = _identity(row)
    if row["labelCount"].lstrip("0") == "1":
        identity["longName"] = _text(row.get("name"), "data-element name")
    return {
        "dataElement": identity,
        "roles": graph_roles(row.get("roles", "")),
        **{
            field: statuses
            for field in STATUS_FIELDS
            if (statuses := graph_statuses(row.get(field, "")))
        },
        "provenance": provenance,
    }


def _value_use(row: dict[str, str], provenance: dict[str, Any]) -> dict[str, Any]:
    return {
        "dataElement": _identity(row),
        "value": row["value"],
        "conceptCode": _concept_code(row["concept"]),
        "conceptTerminology": "ncit",
        "provenance": provenance,
    }


def _find_options(code: str, terminology: str, expand: bool, values: bool) -> None:
    validate_identifier(code, NCIT_CODE_FORM, "conceptCode")
    if terminology != "ncit":
        raise InputValidationError("Only ncit is supported", "terminology")
    for name, value in (("expandDescendants", expand), ("includePermissibleValues", values)):
        if type(value) is not bool:
            raise InputValidationError(f"{name} must be boolean", name)


@dataclass(frozen=True, slots=True)
class _FindRows:
    elements: list[dict[str, str]]
    values: list[dict[str, str]]
    skipped_values: bool
    elements_retrieved_at: str
    values_retrieved_at: str | None


def _find_rows(context: Context, arguments: dict[str, Any]) -> _FindRows:
    if arguments["expandDescendants"]:
        _check_descendant_closure(context, arguments["conceptCode"])
    elements = context.ssis.find_data_elements(
        arguments["conceptCode"],
        expand_descendants=arguments["expandDescendants"],
        maximum=MAX_RESULTS,
    )
    elements_retrieved_at = utc_now_iso()
    values: list[dict[str, str]] = []
    values_retrieved_at = None
    skipped = arguments["includePermissibleValues"] and len(elements) >= MAX_RESULTS
    if arguments["includePermissibleValues"] and not skipped:
        values = context.ssis.find_permissible_values(
            arguments["conceptCode"],
            expand_descendants=arguments["expandDescendants"],
            maximum=MAX_RESULTS - len(elements),
        )
        values_retrieved_at = utc_now_iso()
    return _FindRows(elements, values, skipped, elements_retrieved_at, values_retrieved_at)


def _check_descendant_closure(context: Context, code: str) -> None:
    reached = context.ssis.count_descendant_concepts(code)
    if reached > MAX_DESCENDANT_CLOSURE_CONCEPTS:
        raise PlatformError(
            "bound_exceeded",
            "The descendant closure exceeds the work bound. Choose a narrower concept "
            "or call without expandDescendants.",
            bound="closure_concepts",
            limit=MAX_DESCENDANT_CLOSURE_CONCEPTS,
            reached=reached,
        )


def _page(
    arguments: dict[str, Any],
    token: str | None,
    graphs: list[GraphIdentity],
    rows: _FindRows,
    provenance: dict[str, Any],
) -> dict[str, Any]:
    elements, values = rows.elements, rows.values
    # Keep the cursor tied to graph content, not to this replay's read times.
    content = (elements, values, rows.skipped_values)
    digest = hashlib.sha256(
        json.dumps([sorted(graphs, key=lambda row: row["graph"]), content], sort_keys=True).encode()
    ).hexdigest()[:32]
    position = cursors.decode(token, arguments, indexed=True)
    if token and position.build_id != digest:
        raise PlatformError("cursor_expired", "The joined content changed. Start a new query.")
    size = min(len(elements) + len(values), MAX_RESULTS)
    if token and position.offset >= size:
        raise InputValidationError("The cursor is past the result", "cursor")
    end = min(position.offset + arguments["limit"], size)
    result = _page_items(
        rows, position.offset, end, arguments["includePermissibleValues"], provenance
    )
    result["truncation"] = _truncation(len(elements) + len(values), rows.skipped_values)
    if end < size:
        result["nextCursor"] = cursors.encode(arguments, end, digest)
    return result


def _truncation(count: int, skipped: bool) -> dict[str, Any]:
    return results_cut(count, MAX_RESULTS, skipped=skipped)


def _page_items(
    rows: _FindRows,
    start: int,
    end: int,
    include: bool,
    provenance: dict[str, Any],
) -> dict[str, Any]:
    element_provenance = provenance | {"retrievedAt": rows.elements_retrieved_at}
    data = [_element_use(row, element_provenance) for row in rows.elements[start:end]]
    uses = []
    if rows.values_retrieved_at is not None:
        value_provenance = provenance | {"retrievedAt": rows.values_retrieved_at}
        size = len(rows.elements)
        uses = [
            _value_use(row, value_provenance)
            for row in rows.values[max(0, start - size) : max(0, end - size)]
        ]
    result: dict[str, Any] = {"dataElements": data}
    if include:
        result["permissibleValues"] = uses
    if not data and not uses:
        result["provenance"] = provenance
    return result


def find_data_elements_for_concept(
    context: Context,
    conceptCode: Annotated[
        str, Described("NCIt code of the concept, for example C3262.", pattern=NCIT_CODE_FORM)
    ],
    terminology: Annotated[
        CrossDomainTerminology,
        Described("Terminology of the code; only ncit is served. Default ncit."),
    ] = "ncit",
    release: Annotated[
        str | None,
        Described(
            "NCIt version the Shared SI graph must report, spelled as resolve_release returns it. "
            "A different version is release_mismatch; an absent version is release_not_available. "
            "Without release or expansion, report only the graph's version/date, or omit "
            "provenance.release when its version is absent; do not select or use an EVS "
            "session pin. "
            "With expandDescendants, an omitted release uses normal EVS call/session selection. "
            + RELEASE_DETAIL_GUIDANCE,
            pattern=RELEASE_FORM,
        ),
    ] = None,
    expandDescendants: Annotated[
        bool,
        Described(
            "Also find the data elements that use a descendant of the concept. "
            "First count the closure before data-element joins; at most "
            f"{MAX_DESCENDANT_CLOSURE_CONCEPTS:,} distinct closure concepts including the start "
            "are admitted. Above that bound returns bound_exceeded. Default false."
        ),
    ] = False,
    includePermissibleValues: Annotated[
        bool,
        Described(
            "Also return the permissible values whose value meaning stands for the "
            "concept. Default false."
        ),
    ] = False,
    limit: Annotated[int, count_bound("Most results on a page.", 100, 1000)] = 100,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """Find the caDSR data elements that use an NCIt concept, and optionally the permissible values
    that stand for it.

    includePermissibleValues is the reverse lookup (OP-S04).

    Shared SI merges CDE versions: graph associations identify a public ID only, never
    a version or a value-to-version assignment. caDSR API records keep their item versions.
    dataElement.longName is present unchanged only when the public ID has exactly one distinct
    graph label; otherwise it is absent. A unique label makes no current-version claim.
    For a version's name, call get_data_element with an explicit version.
    Optional workflowStatuses and registrationStatuses are unchanged sorted sets across
    merged versions, unpaired and possibly mixed. For one version's own status pair,
    call get_data_element with that explicit version.
    Roles name every graph path and actual matching conceptCode without inferring a primary flag,
    with optional trimmed integer displayOrder. Use get_data_element for caDSR's primary
    indicator.
    Representation-term use is not covered by this route, so absence does not establish non-use.

    Returns dataElements and, when asked, permissibleValues (on every page, possibly empty),
    with truncation and nextCursor. One page limit and one 1000-result cap cover data-element
    uses first, then value uses. Exceeding the cap or skipping requested value uses because
    elements fill it is inexact truncation; exactly the cap can be complete. Paging is not a cut.
    Each returned use carries the retrieval time of its own graph response. Cursor identity
    depends on the joined content, not on the time of each replay.

    An explicit release must match the Shared SI NCIt graph, even without expansion:
    release_mismatch on a difference, release_not_available when its version is absent.
    Without release or expansion, provenance.release names only the graph's version/date,
    or is absent when the graph names no version; this path neither selects nor uses an EVS pin.
    Expansion retains EVS call/session release selection and requires graph alignment.
    Both actual graph identities remain present. cursor_expired when content changed since
    the cursor; upstream_unavailable when graph metadata cannot be read.
    Expansion counts distinct closure concepts including the start before any data-element
    join; more than 1,000 is bound_exceeded (closure_concepts), never partial joined content.
    """
    _find_options(conceptCode, terminology, expandDescendants, includePermissibleValues)
    arguments = {
        "tool": "find_data_elements_for_concept",
        "conceptCode": conceptCode,
        "terminology": terminology,
        "release": release,
        "expandDescendants": expandDescendants,
        "includePermissibleValues": includePermissibleValues,
        "limit": bounded(limit, MAX_RESULTS, "limit"),
    }
    if expandDescendants:
        cursors.validate_before_selection(cursor, arguments, indexed=True)
    else:
        cursors.decode(cursor, arguments, indexed=True)
    with budgeted(current_budget() or Budget()):
        graphs, arguments["release"] = _graph_state(context, release, expandDescendants)
        cursors.decode(cursor, arguments, indexed=True)
        result = _page(
            arguments,
            cursor,
            graphs,
            _find_rows(context, arguments),
            _provenance(context, graphs),
        )
    _mixed_cache(unkeyed=release is None)
    return result


def _value_options(
    identifier: str | None, element: str | None, value: str | None, release: str | None
) -> tuple[str, str]:
    if release is not None:
        validate_identifier(release, RELEASE_FORM, "release")
    if identifier is not None:
        validate_identifier(identifier, REGISTRY_ID_FORM, "permissibleValueId")
        if element is not None or value is not None:
            raise InputValidationError(
                "Choose permissibleValueId or dataElementId with value", "permissibleValueId"
            )
        raise PlatformError(
            "capability_unavailable",
            "caDSR cannot retrieve a permissible value by id. Use dataElementId with value.",
            capability="OP-C10",
        )
    if not isinstance(element, str):
        raise InputValidationError("dataElementId must be an identifier", "dataElementId")
    validate_identifier(element, REGISTRY_ID_FORM, "dataElementId")
    if not isinstance(value, str):
        raise InputValidationError("value must be text", "value")
    return element, value


def _meaning_primaries(
    meaning: ValueMeaning,
) -> dict[tuple[str, bool, str | None], dict[str, Any]]:
    return {
        (concept["conceptCode"], "terminology" in concept, concept.get("terminology")): dict(
            concept
        )
        for concept in meaning["concepts"]
        if concept["primary"]
    }


def _exact_values(rows: list[PermissibleValue], value: str) -> list[PermissibleValue]:
    matches = [row for row in rows if row["value"] == value]
    if not matches:
        raise PlatformError(
            "not_found",
            "The data element has no such exact permissible value. Check its spelling or version.",
        )
    return matches


def _derivations(rows: list[PermissibleValue]) -> list[PermissibleValueDerivation]:
    groups: dict[str, PermissibleValueDerivation] = {}
    for row in rows:
        meaning = row["valueMeaning"]
        identity: DerivationValueIdentity = {"publicId": row["publicId"], "value": row["value"]}
        if "beginDate" in row:
            identity["beginDate"] = row["beginDate"]
        if "endDate" in row:
            identity["endDate"] = row["endDate"]
        group: PermissibleValueDerivation = {
            "permissibleValue": identity,
            "valueMeaning": {"publicId": meaning["publicId"], "version": meaning["version"]},
            "concepts": meaning["concepts"],
        }
        # Canonicalize mapping keys for equality only; neither list is sorted.
        groups.setdefault(json.dumps(group, sort_keys=True), group)
    return list(groups.values())


def _one_primary(rows: list[PermissibleValue]) -> dict[str, Any]:
    primaries = [_meaning_primaries(row["valueMeaning"]) for row in rows]
    references = primaries[0].copy()
    for primary in primaries[1:]:
        references.update(primary)
    if {len(primary) for primary in primaries} != {1} or len(references) != 1:
        raise PlatformError(
            "upstream_unavailable",
            "Registry data is ambiguous for that value. "
            "Ask the provider to correct its primary concept.",
            surface="cadsr",
            candidates=sorted({key[0] for key in references}),
        )
    reference = next(iter(references.values())).copy()
    del reference["primary"]
    return reference


def _unresolved_reason(reference: dict[str, Any]) -> UnresolvedConceptReason | None:
    if "::" in reference["conceptCode"]:
        return "compound_code"
    if reference.get("terminology") is None:
        return "missing_source"
    if reference["terminology"] != "NCI_CONCEPT_CODE":
        return "non_ncit_source"
    if not re.fullmatch(NCIT_CODE_FORM, reference["conceptCode"]):
        _malformed("NCIt concept code", "cadsr")
    return None


def get_concept_for_permissible_value(
    context: Context,
    permissibleValueId: Annotated[
        str | None,
        Described(
            "Requested from caDSR (OP-C10); not served yet, so a value is refused with "
            "capability_unavailable. Leave unset and give dataElementId and value.",
            pattern=REGISTRY_ID_FORM,
        ),
    ] = None,
    dataElementId: Annotated[
        str | None,
        Described(
            "Public id of the data element that lists the value, for example 2200604. "
            "Give it with value.",
            pattern=REGISTRY_ID_FORM,
        ),
    ] = None,
    value: Annotated[
        str | None,
        Described(
            "The permissible value exactly as the data element lists it, for example "
            "Male; compared by exact, case-sensitive equality. Give it with "
            "dataElementId."
        ),
    ] = None,
    release: NcitRelease = None,
    version: Annotated[
        str | None,
        Described(
            "caDSR data element item version, for example 1.0. Leave unset for the API's latest.",
            pattern=ITEM_VERSION_FORM,
        ),
    ] = None,
) -> dict[str, Any]:
    """Find the primary concept reference that a permissible value stands for.

    permissibleValueId is capability_unavailable until caDSR serves it (OP-C10).

    Returns the value meaning's explicitly flagged primary concept from the caDSR API,
    at version or the API's latest item version. release selects the pinned NCIt concept,
    not the caDSR item version. Provenance names the caDSR and EVS reads, without Shared SI
    graphs. The value is compared exactly, without trimming or case folding; neither array
    order nor display order supplies a missing primary flag.

    Only exact NCI_CONCEPT_CODE and a standalone NCIt code resolve through EVS.
    Otherwise returns conceptReference, unresolvedReason and permissibleValue with caDSR-only
    provenance. Reasons in precedence order: compound_code, missing_source, non_ncit_source.
    Codes and sources remain unchanged, including code::value and explicit null sources.
    Unresolved references make no NCIt concept request, but may perform release discovery.
    Both results include caDSR derivations grouped by permissible value and value meaning.
    Identical groups collapse; different ordered concept lists stay separate. Derivations
    do not resolve qualifiers or change the primary-only EVS concept. A derivation's
    permissibleValue keeps the beginDate and endDate caDSR gives it; ended values are found too,
    so check endDate.

    not_found when the selected version has no such value; upstream_unavailable when primary
    evidence is missing, invalid or conflicting; identical code/source presence/value collapse.
    capability_unavailable for permissibleValueId (OP-C10). Secured callers need both
    data-element and concept child permissions before any reads.
    """
    element, value = _value_options(permissibleValueId, dataElementId, value, release)
    if version is not None:
        validate_identifier(version, ITEM_VERSION_FORM, "version")
    require_operation("get_concept_for_permissible_value", {})
    with budgeted(current_budget() or Budget()):
        selected = _selected(context, release)
        require("get_data_element")
        data = cadsr_content.get_data_element(
            context, publicId=element, version=version, include=["permissibleValues"]
        )
        rows = _exact_values(data["permissibleValues"], value)
        reference = _one_primary(rows)
        require("get_concept")
        derivations = _derivations(rows)
        identity = {
            "dataElement": {"publicId": element, "version": data["version"]},
            "value": value,
        }
        reason = _unresolved_reason(reference)
        if reason is not None:
            _mixed_cache()
            return {
                "conceptReference": reference,
                "unresolvedReason": reason,
                "permissibleValue": identity,
                "derivations": derivations,
                "provenance": data["provenance"],
            }
        code = reference["conceptCode"]
        raw = context.evs.get_concept(code, release=selected, include="minimal")
        if raw.get("code") != code:
            _malformed("concept identity", "evs")
        result = content.project_concept(context, selected, raw, [])
        provenance = result["provenance"]
        result["provenance"] = provenance | {
            "registry": data["provenance"]["release"],
            "upstream": provenance["upstream"]
            | {
                "cadsr": {
                    key: origin
                    for key, origin in data["provenance"].items()
                    if key not in ("retrievedAt", "correlationId")
                }
            },
        }
        result["permissibleValue"] = identity
        result["derivations"] = derivations
    _mixed_cache()
    return result


def _stored_options(code: str, commons: str, identifier: str | None) -> None:
    validate_identifier(code, NCIT_CODE_FORM, "conceptCode")
    if not isinstance(commons, str) or not commons.strip():
        raise InputValidationError("commons must be nonblank text", "commons")
    if identifier is not None:
        validate_identifier(identifier, REGISTRY_ID_FORM, "dataElementId")
        if commons == "GDC":
            raise PlatformError(
                "capability_unavailable",
                "GDC cannot select a data element. Omit dataElementId or use a CRDC commons.",
                capability="GDC data-element selector",
            )


def gdc_maps(
    context: Context, selected: ReleaseContext, code: str
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, Any]]:
    """Read exact pinned GDC mappings and the independently verified map-set identity."""
    require("resolve_stored_value")
    mapset = context.evs.get_gdc_mapset(selected)
    source = {"mapset": mapset["code"], "version": mapset["version"]}
    attribution = attribution_of(mapset, "evs")
    require("resolve_stored_value")
    rows = context.evs.get_gdc_maps(code, selected)
    provenance = live_provenance(
        release_ref("ncit", selected.version, selected.date),
        "evs_rest",
        uri=context.evs.uri(concept_path(selected.pinned_terminology, code) + "/maps"),
        upstream={
            "mapset": {
                "sourceUri": context.evs.uri("/api/v1/mapset/NCIt_Maps_To_GDC"),
                "record": mapset,
            }
        },
        attribution=attribution,
    )
    found = [
        row
        for row in rows
        if _text(row.get("targetTerminology"), "GDC target terminology", "evs") == "GDC"
    ]
    # The label says GDC, so none of these is a map into the concept, whatever its target code.
    verify_maps(found, code, selected.terminology, selected.version, context.evs.http._redact)
    if any(row.get("mapsetCode") not in (None, "", mapset["code"]) for row in found):
        _malformed("GDC map (it names a map set other than NCIt_Maps_To_GDC)", "evs")
    return found, source, provenance


def _gdc_value(
    row: dict[str, Any],
    source: dict[str, str],
    provenance: dict[str, Any],
) -> dict[str, Any]:
    for key in ("targetName", "targetCode"):
        if not isinstance(row.get(key), str):
            _malformed("GDC stored value", "evs")
    record = {
        "value": row["targetName"],
        "field": row["targetCode"],
        "source": source,
        "provenance": with_attribution(
            provenance | {"upstream": provenance["upstream"] | {"map": row}}, row, "evs"
        ),
    }
    return record


def _gdc(context: Context, selected: ReleaseContext, code: str) -> dict[str, Any]:
    rows, source, provenance = gdc_maps(context, selected, code)
    if len(rows) > MAX_RESULTS:
        raise PlatformError(
            "bound_exceeded",
            "GDC mappings exceed the result bound. Try a concept with fewer GDC maps.",
            bound="results",
            limit=MAX_RESULTS,
            reached=len(rows),
        )
    values = gdc_values(rows, source, provenance)
    return _stored_result(values, [source], True, provenance)


def gdc_values(
    rows: list[dict[str, Any]],
    source: dict[str, str],
    provenance: dict[str, Any],
) -> list[dict[str, Any]]:
    """Preserve the exact route's GDC literals and original map rows without backfilled fields."""
    return [_gdc_value(row, source, provenance) for row in rows]


def _stored_result(
    values: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    binding: bool,
    provenance: dict[str, Any],
) -> dict[str, Any]:
    result = {
        "storedValues": values,
        "confidence": "asserted" if values else "none",
        "evidence": {"sources": sources, "valueLevelBinding": binding, "coverage": len(values)},
    }
    if not values:
        result["provenance"] = provenance
    return result


def crosswalk(
    context: Context, selected: ReleaseContext, code: str, commons: str, identifier: str | None
) -> tuple[dict[str, Any], dict[str, object]]:
    """Read a commons' stored values, with the origin of the read whether or not it has any."""
    maps, origin = cadsr_content.read_code_maps(context)
    provenance = origin | {
        "release": release_ref("ncit", selected.version, selected.date),
        "registry": {"registry": "cadsr"},
    }
    rows = [
        row
        for row in maps
        if commons in row["usedBy"]
        and (identifier is None or row["dataElement"]["publicId"] == identifier)
    ]
    sources = [{"crosswalk": "CRDC", "dataElement": row["dataElement"]} for row in rows]
    values = _crosswalk_values(rows, sources, code, provenance)
    binding = any(row["valueLevelBinding"] for row in rows)
    return _stored_result(values, sources, binding, provenance), origin


def _crosswalk_values(
    rows: list[dict[str, Any]], sources: list[dict[str, Any]], code: str, provenance: dict[str, Any]
) -> list[dict[str, Any]]:
    values = []
    for row, source in zip(rows, sources, strict=True):
        for value in row["values"]:
            if code in value.get("conceptCode", "").split(":"):
                values.append(
                    value
                    | {
                        "field": _text(row.get("crdcName"), "CRDC field name", "cadsr"),
                        "source": source,
                        "provenance": row["provenance"]
                        | {"release": provenance["release"], "registry": {"registry": "cadsr"}},
                    }
                )
    return values


def resolve_stored_value(
    context: Context,
    conceptCode: Annotated[
        str,
        Described(
            "Single NCIt code, for example C3262. CRDC matches one complete ':'-separated "
            "component of the upstream binding.",
            pattern=NCIT_CODE_FORM,
        ),
    ],
    commons: Annotated[
        str,
        Described(
            "Data commons whose stored value to find, for example GDC. The name must match "
            "exactly, letter case included."
        ),
    ],
    release: NcitRelease = None,
    dataElementId: Annotated[
        str | None,
        Described(
            "Public id of one caDSR data element to restrict a CRDC commons to, for "
            "example 2179689. The GDC cannot apply it.",
            pattern=REGISTRY_ID_FORM,
        ),
    ] = None,
) -> dict[str, Any]:
    """Find the literal value a data commons stores for an NCIt concept, through exact pinned
    concept maps and the GDC map-set identity, or through the CRDC crosswalk.

    commons is the GDC (its mapset) or a CRDC commons (the crosswalk).

    CRDC matches one complete, nonempty ':'-separated component of the upstream conceptCode,
    never a substring. Each match retains that full conceptCode unchanged, including compounds;
    component membership does not assert equivalence to the compound.

    Returns storedValues with their literal, field, source and provenance; CRDC values also
    carry conceptCode and, as caDSR gives them, beginDate and endDate; ended values are returned
    too, so check endDate. Confidence and evidence describe the response and its coverage. With
    no binding there are no values, confidence none and coverage zero; the preferred term is
    never substituted.

    capability_unavailable for dataElementId on the GDC; release_mismatch when the GDC mapset is
    another release; bound_exceeded when the exact route returns more than 1000 GDC rows;
    upstream_unavailable when a source cannot be read.
    """
    _stored_options(conceptCode, commons, dataElementId)
    require_operation("resolve_stored_value", {"commons": commons})
    with budgeted(current_budget() or Budget()):
        selected = _selected(context, release)
        result = (
            _gdc(context, selected, conceptCode)
            if commons == "GDC"
            else crosswalk(context, selected, conceptCode, commons, dataElementId)[0]
        )
    _mixed_cache()
    return result


def _dataset(
    name: str, raw_date: str | None, surface: str, version: str | None, provenance: dict[str, Any]
) -> dict[str, Any]:
    result = {"name": name, "date": _date(raw_date, surface), "provenance": provenance}
    if version is not None:
        result["version"] = version
    return result


def _alignment_datasets(context: Context) -> list[dict[str, Any]]:
    # Status discovery stays fresh and does not establish or replace a content pin.
    selected = resolve_evs_release(context.evs, "ncit", context.settings.release_channel)
    provenance = live_provenance(
        release_ref("ncit", selected.version, selected.date),
        "evs_rest",
        uri=context.evs.uri("/api/v1/metadata/terminologies"),
        upstream={
            "terminology": selected.terminology,
            "version": selected.version,
            "date": selected.date,
        },
    )
    datasets = [_dataset("ncit", selected.date, "evs", selected.version, provenance)]
    graphs = context.ssis.get_graph_identities()
    graph_provenance = _provenance(context, graphs)
    for row in graphs:
        name = "ssis_ncit_graph" if row["graph"] == NCIT_GRAPH else "ssis_cadsr_graph"
        version = row.get("version")
        if row["graph"] == NCIT_GRAPH:
            if version is None:
                raise PlatformError(
                    "release_not_available",
                    "Shared SI has no NCIt release identity. Ask the provider to publish it.",
                    source=NCIT_GRAPH,
                )
            graph_release = release_ref("ncit", version, _date(row["date"], "ssis"))
        else:
            graph_release = {"registry": "cadsr"}
        datasets.append(
            _dataset(
                name,
                row["date"],
                "ssis",
                row.get("version"),
                graph_provenance | {"release": graph_release},
            )
        )
    state = export_state(context.cadsr.export_http.get_text(EXPORT_FOLDER))
    export_provenance = live_provenance(
        {"registry": "cadsr"},
        "cadsr_export",
        uri=context.cadsr.export_http.url(EXPORT_FOLDER),
        upstream={
            "generatedAt": state.generated_at,
            "sourceDistribution": state.source_distribution,
        },
    )
    datasets.append(_dataset("cadsr_export", state.generated_at, "cadsr", None, export_provenance))
    return datasets


def get_release_alignment(
    context: Context,
    maxIntervalDays: Annotated[
        int,
        Described(
            "Largest gap in days between the dates of the datasets before a warning is "
            "added. Default 31; not below 0."
        ),
    ] = 31,
) -> dict[str, Any]:
    """Compare the dates of NCIt, both Shared SI graphs and the caDSR export, to see whether a join
    of them describes one content state.

    Returns four independent states with ISO dates, intervalDays (the largest gap between any
    two) and a warning only when intervalDays exceeds maxIntervalDays. A graph difference is
    reported here, not rejected, and no registry release is invented.

    invalid_request for a negative or non-integer threshold; upstream_unavailable when a state
    cannot be read.
    """
    if type(maxIntervalDays) is not int or maxIntervalDays < 0:
        raise InputValidationError(
            "maxIntervalDays must be a nonnegative integer", "maxIntervalDays"
        )
    with budgeted(current_budget() or Budget()):
        datasets = _alignment_datasets(context)
    dates = [date.fromisoformat(row["date"]) for row in datasets]
    interval = (max(dates) - min(dates)).days
    result = {"datasets": datasets, "intervalDays": interval}
    if interval > maxIntervalDays:
        result["warning"] = (
            f"Dataset dates are {interval} days apart, exceeding maxIntervalDays {maxIntervalDays}."
        )
    select_cache_hint(resolution=True)
    return result
