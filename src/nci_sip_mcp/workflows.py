"""Bounded workflows over the same content producers as the fine-grained tools."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import batched
from typing import Annotated, Any, NotRequired, TypedDict

from . import cadsr_matching, content, seam
from .bounds import HARD_MAX_EDGES, Budget, budgeted, current_budget
from .caching import select_cache_hint
from .cadsr import CountDifference
from .catalogue import exclusion_codes, load_catalogue
from .context import Context
from .errors import InputValidationError, PlatformError
from .models import Truncation, results_cut
from .parameters import (
    RELEASE_DETAIL_GUIDANCE,
    Described,
    MatchFiltersInput,
    NcitRelease,
    count_bound,
    describe_fields,
)
from .permissions import require, require_operation
from .release import ReleaseContext
from .release_selection import implicit_selection
from .validation import (
    NCIT_CODE_FORM,
    RELEASE_FORM,
    bounded,
    validate_identifier,
)


class DictionaryColumn(TypedDict):
    name: str
    description: NotRequired[str]
    sampleValues: NotRequired[list[str]]


describe_fields(
    DictionaryColumn,
    name="Column name as written in the dictionary, for example primary_site.",
    description="What the column holds, in words; it is sent as the entity's user tip.",
    sampleValues='Example values of the column, for example ["male", "female"]; they are '
    "aligned to value meanings.",
)


def _ground_options(code: str | None, text: str | None, commons: str | None) -> None:
    if (code is None) == (text is None):
        raise InputValidationError("Give exactly one of conceptCode or text", "conceptCode")
    if code is not None:
        validate_identifier(code, NCIT_CODE_FORM, "conceptCode")
    if text is not None:
        cadsr_matching._text(text, "text")
    if commons is not None:
        cadsr_matching._text(commons, "commons")


def _text_code(context: Context, text: str, selected: ReleaseContext) -> str:
    require("search_concepts")
    pin = None if implicit_selection() else selected.version
    try:
        found = content.search_concepts(context, "ncit", text, pin)["results"]
    except InputValidationError as exc:
        # Fixed options, validated release/text and no cursor leave only query refusal here.
        raise InputValidationError(str(exc), "text") from exc
    if not found:
        raise PlatformError(
            "not_found", "No concept matches. Try other text or give a conceptCode."
        )
    return found[0]["concept"]["code"]


def _hop(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return rows[: seam.MAX_RESULTS], results_cut(len(rows), seam.MAX_RESULTS)


def _ground_hops(
    context: Context,
    selected: ReleaseContext,
    code: str,
    commons: str | None,
    requested_release: str | None,
) -> dict[str, Any]:
    require("find_data_elements_for_concept")
    graphs, _ = seam._graph_state(context, requested_release, False)
    elements = context.ssis.find_data_elements(code, maximum=seam.MAX_RESULTS)
    element_provenance = seam._provenance(context, graphs)
    values = context.ssis.find_permissible_values(code, maximum=seam.MAX_RESULTS)
    provenance = seam._provenance(context, graphs)
    hops = {
        "dataElements": [seam._element_use(row, element_provenance) for row in elements],
        "permissibleValues": [seam._value_use(row, provenance) for row in values],
    }
    if commons is not None:
        # ground_value preflighted the fixed request grants; stored producers recheck expiry.
        if commons == "GDC":
            rows, source, origin = seam.gdc_maps(context, selected, code)
            hops["storedValues"] = seam.gdc_values(rows[: seam.MAX_RESULTS + 1], source, origin)
            provenance = provenance | {"upstream": provenance["upstream"] | {"gdc": origin}}
        else:
            stored, origin = seam.crosswalk(context, selected, code, commons, None)
            hops["storedValues"] = stored["storedValues"]
            provenance = provenance | {"upstream": provenance["upstream"] | {"cadsr": origin}}
    return _bounded_hops(hops, provenance)


def _bounded_hops(
    hops: dict[str, list[dict[str, Any]]], provenance: dict[str, Any]
) -> dict[str, Any]:
    result: dict[str, Any] = {"provenance": provenance}
    cuts = {}
    for name, rows in hops.items():
        result[name], cuts[name] = _hop(rows)
    cut = next((record for record in cuts.values() if record["occurred"]), None)
    result["truncation"] = (cut | {"perHop": cuts}) if cut else {"occurred": False}
    return result


def ground_value(
    context: Context,
    conceptCode: Annotated[
        str | None,
        Described(
            "NCIt code of the concept to ground, for example C3262. Give exactly one of "
            "conceptCode and text.",
            pattern=NCIT_CODE_FORM,
        ),
    ] = None,
    text: Annotated[
        str | None,
        Described(
            "Words naming the concept, for example lung carcinoma; the first result of a "
            "lexical search is used and named in the result. Give exactly one of "
            "conceptCode and text."
        ),
    ] = None,
    commons: Annotated[
        str | None,
        Described(
            "Data commons whose stored values to add, for example GDC. The name must match "
            "exactly, letter case included: another spelling gives an empty list. Leave unset "
            "for no stored values."
        ),
    ] = None,
    release: Annotated[
        str | None,
        Described(
            "NCIt release for the EVS concept, spelled as resolve_release returns it. "
            "Leave unset for normal "
            "EVS channel selection, held in stateful handshake HTTP sessions and stdio "
            "connections. Sessionless 2026-07-28 HTTP resolves per call. An explicit release "
            "must also match the Shared SI NCIt graph: release_mismatch on a difference, "
            "release_not_available when its version is absent. Graph provenance reports "
            "only the graph's version/date or omits release; it never carries the EVS pin. "
            "For stable EVS content, pass concept.provenance.release.identifier explicitly "
            "and handle graph alignment errors. " + RELEASE_DETAIL_GUIDANCE,
            pattern=RELEASE_FORM,
        ),
    ] = None,
) -> dict[str, Any]:
    """Use these results as candidates for curator review, not as approved mappings.

    Ground a concept, or a text that names one, in both EVS and caDSR: the concept, the data
    elements and permissible values that use it, and optionally a commons' stored values.
    Data element uses name every graph role and actual matching conceptCode, with optional
    integer displayOrder; the graph gives no primary flag, so use get_data_element for
    caDSR's primary indicator.
    dataElement.longName is present unchanged only when the public ID has exactly one distinct
    graph label; otherwise it is absent. A unique label makes no current-version claim.
    For a version's name, call get_data_element with an explicit version.
    Optional workflowStatuses and registrationStatuses are unchanged sorted sets across
    the graph's merged versions, unpaired and possibly mixed. For one version's own
    status pair, call get_data_element with that explicit version.
    Representation-term use is not covered by this route, so absence does not establish non-use.

    Text is bounded by its inputSchema maxLength; longer input is refused with invalid_request
    before any upstream or index work, never shortened.

    Returns the concept, dataElements, permissibleValues and, with commons, storedValues.
    The concept keeps normal EVS release selection. The graph hops and result-level provenance
    name the graph's NCIt version/date, or omit release when its version is absent; an omitted
    release never uses the EVS pin for those graph reads. An explicit release must also match
    the graph: release_mismatch on a difference, release_not_available for an absent version.
    Both graph identities remain present. Each hop holds at most 1000 results; a cut reports
    a full perHop truncation record and never cuts another hop.
    GDC values come from the exact pinned concept maps plus a separately verified map-set
    identity, CRDC values from the caDSR crosswalk; their request origins remain present even
    when the stored-value hop is empty.

    not_found when text matches no concept (try other text or a conceptCode); invalid_request
    unless exactly one of the two is given; upstream_unavailable when a source cannot be read.
    """
    _ground_options(conceptCode, text, commons)
    require_operation("ground_value", {"text": text, "commons": commons})
    if release is not None:
        validate_identifier(release, RELEASE_FORM, "release")
    if text is not None:
        content._search_target(context, "ncit", release, text, "lexical", 10, "text")
    with budgeted(current_budget() or Budget()):
        selected = seam._selected(context, release)
        code = conceptCode if conceptCode is not None else _text_code(context, text or "", selected)
        pin = None if implicit_selection() else selected.version
        require("get_concept")
        concept = content.get_concept(context, "ncit", code, pin)
        result = {"concept": concept} | _ground_hops(context, selected, code, commons, release)
    seam._mixed_cache()
    return result


def _column(column: DictionaryColumn) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(column, dict) or set(column) - set(DictionaryColumn.__annotations__):
        raise InputValidationError("Use name, description and sampleValues only", "columns")
    entity = {"entity": cadsr_matching._text(column.get("name"), "columns.name")}
    if "description" in column:
        entity["entityUserTip"] = cadsr_matching._text(column["description"], "columns.description")
    samples = column.get("sampleValues", [])
    if not isinstance(samples, list):
        raise InputValidationError("Must be a list of text values", "columns.sampleValues")
    for sample in samples:
        cadsr_matching._text(sample, "columns.sampleValues")
    return entity, samples


def _align_columns(context: Context, samples: list[list[str]]) -> list[cadsr_matching.ValueMatches]:
    headers = cadsr_matching._vm_headers("restricted", None)
    responses: dict[tuple[str, ...], cadsr_matching.ValueMatches] = {}
    aligned = []
    for values in samples:
        column = cadsr_matching.ValueMatches([], {})
        for start, batch in enumerate(batched(values, 10, strict=False)):
            if batch not in responses:
                responses[batch], _ = cadsr_matching.match_values(context, list(batch), headers)
            found = responses[batch]
            column.matches.extend(found.matches)
            column.differences.update(
                (10 * start + index, difference) for index, difference in found.differences.items()
            )
        aligned.append(column)
    return aligned


def harmonize_data_dictionary(
    context: Context,
    columns: Annotated[
        list[DictionaryColumn],
        Described(
            "The columns of the data dictionary to match, 1 to 10. Each has a name and "
            "may have a description and sample values.",
            min_items=1,
            max_items=10,
        ),
    ],
    filters: MatchFiltersInput = None,
) -> dict[str, Any]:
    """caDSR has deprecated the CDE Match operation used for data-element matching;
    no replacement is available. These calls continue while caDSR serves the
    operation. Withdrawal is reported as upstream_unavailable.

    Use these results as candidates for curator review, not as approved mappings.

    Match the columns of a data dictionary to caDSR data elements, aligning their sample values,
    in one call.

    Its CDE matching calls require a caDSR credential accepted by the configured endpoint; the
    staging endpoint also needs the NIH VPN.

    Each column name, description and sample value is bounded by its inputSchema maxLength;
    longer input is refused with invalid_request before any upstream work, never shortened.
    Each column's sampleValues list is bounded by inputSchema maxItems, a provisional
    owner-selected aggregate-work limit, not measured vmMatch capacity or a deadline guarantee.
    Excess is invalid_request before any upstream call, never truncated; omitted and empty
    lists keep their meaning. Existing vmMatch batching is unchanged.

    Returns the columns in caller order, each with every platform match and its aligned sample
    values, plus the names that matched nothing. Results are computed from the text given. A
    warning names each column or sample value for which caDSR announced another number of matches
    than it sent, with both numbers, unless the 10 matches asked for each column explain it.

    A sample-value group without matches is empty only when vmMatch reports the string
    numberOfMatches "0" and apiResponse.type "S"; other malformed groups still fail the call.

    invalid_request for bad input, before any request. Any failed request fails the whole call
    and never becomes an empty match: timeout or upstream_unavailable.
    """
    prepared = [_column(column) for column in cadsr_matching._list(columns, "columns")]
    headers = cadsr_matching._headers(filters, 10)
    require_operation("harmonize_data_dictionary", {"columns": columns})
    with budgeted(current_budget() or Budget()):
        groups, provenance = cadsr_matching.match_entities(
            context, [entity for entity, _ in prepared], headers, 10
        )
        alignment = _align_columns(context, [samples for _, samples in prepared])
    select_cache_hint(resolution=False, computed=True)
    return _dictionary_result(columns, groups, alignment, provenance)


def _dictionary_result(
    columns: list[DictionaryColumn],
    groups: list[cadsr_matching.EntityMatches],
    alignment: list[cadsr_matching.ValueMatches],
    provenance: dict[str, Any],
) -> dict[str, Any]:
    results = [
        {
            "name": column["name"],
            "matches": group.matches,
            "permissibleValueAlignment": aligned.matches,
        }
        for column, group, aligned in zip(columns, groups, alignment, strict=True)
    ]
    differences: dict[str, CountDifference] = {}
    for index, (group, aligned) in enumerate(zip(groups, alignment, strict=True)):
        if group.difference:
            differences[f"columns[{index}]"] = group.difference
        for sample in sorted(aligned.differences):
            differences[f"columns[{index}].sampleValues[{sample}]"] = aligned.differences[sample]
    return {
        "columns": results,
        "unmatched": [column["name"] for column in results if not column["matches"]],
        "provenance": provenance,
    } | cadsr_matching.difference_warning(differences)


def _exclusions(graph: dict[str, Any], code: str) -> list[dict[str, Any]]:
    return [
        {
            "code": edge["targetCode"],
            "terminology": edge["targetTerminology"],
            "edge": edge,
            "provenance": edge["provenance"],
        }
        for edge in graph["edges"]
        if edge["sourceCode"] == code and edge["provenance"].get("polarity") == "negative"
    ]


def _cohort(
    context: Context, selected: ReleaseContext, code: str, budget: Budget, negative: bool
) -> dict[str, Any]:
    depth, maximum = budget.depth, budget.nodes
    require("get_concept_neighborhood")
    exclusions = exclusion_codes(context.settings, "ncit")
    load_catalogue(context.evs, selected, exclusions)
    # Roles are read independently: a small cohort bound must not hide an exclusion.
    budget.depth, budget.nodes, budget.edges = 1, 1000, HARD_MAX_EDGES
    roles = content._graph_record(
        content._graph(context, selected, code, ["role"], budget, exclusions=exclusions)
    )
    excluded = _exclusions(roles, code)
    withheld = set() if negative else {row["code"] for row in excluded}
    budget.depth, budget.nodes = depth, maximum + len(withheld) + 1
    require("get_concept_hierarchy")
    graph = content._graph_record(content._graph(context, selected, code, ["child"], budget))
    return _cohort_result(graph, roles, excluded, withheld, maximum)


def _cohort_result(
    graph: dict[str, Any],
    roles: dict[str, Any],
    excluded: list[dict[str, Any]],
    withheld: set[str],
    maximum: int,
) -> dict[str, Any]:
    members = [node["code"] for node in graph["nodes"] if node["code"] not in withheld]
    codes = members[:maximum]
    cut = _cohort_cut(graph["truncation"], roles["truncation"], len(members), maximum)
    present = set(codes)
    edges = [edge for edge in graph["edges"] if {edge["sourceCode"], edge["targetCode"]} <= present]
    root = graph["nodes"][0]
    return {
        **_cohort_concept_fields(root),
        "codes": codes,
        "excluded": excluded,
        "edges": edges + [row["edge"] for row in excluded],
        "truncation": cut,
        "provenance": root["provenance"],
    }


def _cohort_concept_fields(root: dict[str, Any]) -> dict[str, bool | str]:
    fields = {"active": root["active"]}
    if "status" in root:
        fields["status"] = root["status"]
    if "stage" in root:
        fields["stage"] = root["stage"]
    return fields


def _cohort_cut(
    cut: Mapping[str, Any], role_cut: Mapping[str, Any], count: int, maximum: int
) -> dict[str, Any]:
    result = dict(cut)
    if count > maximum:
        result = Truncation(
            occurred=True,
            bound="nodes",
            limit=maximum,
            reached=maximum,
            omitted=count - maximum,
            exact=False,
        ).to_dict()
    if role_cut["occurred"] and role_cut["bound"] != "depth":
        result = dict(role_cut)
    return result


def expand_cohort(
    context: Context,
    conceptCode: Annotated[
        str,
        Described(
            "NCIt code of the concept whose cohort to expand, for example C3262.",
            pattern=NCIT_CODE_FORM,
        ),
    ],
    release: NcitRelease = None,
    maxDepth: Annotated[int, count_bound("How many levels of descendants to include.", 2, 4)] = 2,
    includeNegative: Annotated[
        bool,
        Described(
            "Keep the codes an exclusion role withholds in codes; they are listed in "
            "excluded either way. Default false."
        ),
    ] = False,
    maxNodes: Annotated[
        int, count_bound("Most codes to return, the concept itself included.", 200, 1000)
    ] = 200,
) -> dict[str, Any]:
    """Expand an NCIt concept into the cohort of its descendants, leaving out the codes its own
    exclusion roles withhold.

    Returns active and status of the concept asked about, as EVS gives them (active is false for
    a retired concept), plus its derived stage, codes, excluded (every exclusion assertion,
    whether or not the code is kept), edges and truncation naming any bound that omitted content.
    The root uses a minimal read and does not fetch properties, so its stage may differ from
    a detailed concept read when it requests properties or semantic type.
    The root and each assertion cite the pinned batch that supplied it, distinguishing role reads
    from hierarchy reads. The role and descendant walks each keep the hard traversal edge bound,
    regardless of maxNodes. Only the root's exclusion roles govern the cohort, not those of
    descendants, and they withhold the named code alone: its descendants in the cohort stay in
    codes.

    not_found for an unknown code; bound_exceeded when the request limit is spent before a
    result exists; release_not_available when a stateful handshake HTTP session's or stdio
    connection's pinned release is withdrawn; upstream_unavailable otherwise.
    Sessionless 2026-07-28 HTTP resolves omitted releases per call.
    """
    validate_identifier(conceptCode, NCIT_CODE_FORM, "conceptCode")
    require_operation("expand_cohort", {})
    if type(includeNegative) is not bool:
        raise InputValidationError("includeNegative must be boolean", "includeNegative")
    budget = Budget(
        depth=bounded(maxDepth, 4, "maxDepth"), nodes=bounded(maxNodes, 1000, "maxNodes")
    )
    with budgeted(budget):
        selected = seam._selected(context, release)
        # Before the walks, which withdraw it when the deadline cuts them.
        select_cache_hint(resolution=False, implicit=implicit_selection())
        return _cohort(context, selected, conceptCode, budget, includeNegative)
