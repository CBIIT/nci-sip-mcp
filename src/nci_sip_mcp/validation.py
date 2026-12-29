"""Validation rules and closed sets for the public service."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal, get_args
from urllib.parse import urlsplit

from .bounds import HARD_MAX_NODES
from .errors import InputValidationError

# Owner-selected Shared SI work bound (#391, 7 December 2026), not platform capacity.
# Count distinct closure concepts including the start before any data-element join;
# remeasure closure-query time against the call deadline before changing the limit.
MAX_DESCENDANT_CLOSURE_CONCEPTS = 1000

type PolicyReason = Literal[
    "authorization",
    "logical_limit",
    "attempt_limit",
    "concurrency_limit",
    "deadline",
    "response_limit",
    "byte_limit",
    "accounting",
    "closed",
    "transport",
]
type BodyState = Literal["complete", "proven_empty", "unreadable"]
RedirectTarget = Literal["same_origin", "different_origin"]
AdmissionBound = Literal["tool_starts_per_window", "concurrent_mcp_calls"]
ErrorDetailKey = Literal[
    "parameter",
    "reason",
    "identifiers",
    "requested",
    "source",
    "found",
    "served",
    "surface",
    "status",
    "attempts",
    "retryAfter",
    "redirectTarget",
    "candidates",
    "seconds",
    "bound",
    "limit",
    "reached",
    "windowMs",
    "capability",
    "cursorRelease",
    "currentRelease",
    "missingCodes",
]


def _answer_field_set(*rows: tuple[str, str]) -> frozenset[str]:
    return frozenset(
        f"{record}.{field}"
        for records, fields in rows
        for record in records.split()
        for field in fields.split()
    )


# These names are qualified by the defining output record, not by the spelling of a
# dotted error message. Every schema-declared leaf must have one owner. Values that
# can come from source content, even after verification or projection, remain source.
SERVER_ANSWER_FIELDS = _answer_field_set(
    (
        "Provenance GraphProvenance TraversalProvenance _ProvenanceFields",
        "source servedBy retrievedAt correlationId sourceUri",
    ),
    ("TraversalProvenance", "depth direction polarity"),
    ("Relationship", "kind"),
    ("RegistryReference", "registry"),
    ("Untruncated", "occurred"),
    ("Truncated", "occurred bound limit reached omitted exact"),
    (
        (
            "ClassificationSchemesResult CodeMapResource CodeMapsResult ConceptSearch "
            "ContextsResult DataElementUses Hierarchy MapsetEntriesResult Neighborhood"
        ),
        "nextCursor",
    ),
    ("CatalogueRelationship", "kind polarity"),
    ("CodeMap", "coverage valueLevelBinding"),
    ("ConceptAssociation", "role"),
    ("ConceptBatch", "missing"),
    ("CrosswalkSource", "crosswalk"),
    ("DataElementMatch", "entity"),
    ("DataElementMatches ValueMeaningMatches ReleaseAlignment HarmonizedDictionary", "warning"),
    ("DatasetRelease HarmonizedColumn", "name"),
    ("Edge", "sourceTerminology targetTerminology"),
    ("ErrorRecord", "code correlationId details message"),
    ("ErrorRecord.details", "redirectTarget windowMs withheld"),
    ("ExcludedCode Replacement", "terminology"),
    ("HarmonizedDictionary", "unmatched"),
    ("IndexManifestResult", "builtAt concepts embedding"),
    ("MapsetEntriesResult", "mapsetCode"),
    ("PermissibleValueIdentity", "value"),
    ("RankedConcept", "score"),
    ("RegistryReleaseResult", "published"),
    ("ReleaseAlignment", "intervalDays"),
    ("ResolvedReleaseResult", "channel terminology"),
    ("SearchResult", "truncated"),
    ("SearchSchemaRow SearchSummaryRow", "group name title"),
    ("SearchSchemaRow", "inputSchema outputSchema"),
    ("SearchSummaryRow", "summary summaryTruncated"),
    ("StoredValueEvidence", "coverage valueLevelBinding"),
    ("StoredValuesResult", "confidence"),
    ("Subset ValueSetMember", "terminology"),
    ("UnresolvedPermissibleValueConcept", "unresolvedReason"),
    ("ValueSetExpansion", "total"),
    ("ValueUse", "conceptTerminology"),
)
SOURCE_ANSWER_FIELDS = _answer_field_set(
    ("Provenance GraphProvenance TraversalProvenance _ProvenanceFields", "attribution upstream"),
    ("TraversalProvenance", "defining evidence group qualifiers"),
    ("ReleaseReference", "date identifier terminology"),
    ("GraphReference", "date graph version"),
    ("Relationship", "code name"),
    ("APIConcept", "conceptCode longName terminology"),
    ("CatalogueRelationship Subset", "code name"),
    ("CatalogueRelationship", "terminology"),
    (
        "CitedItem DataElementConcept ValueMeaning",
        "beginDate dateModified endDate longName publicId version",
    ),
    ("ClassificationScheme", "beginDate context dateModified endDate longName publicId version"),
    ("CodeMap", "crdcName usedBy"),
    ("CodeMapIdentity", "publicId version"),
    ("CodeMapValue", "beginDate conceptCode endDate value"),
    ("Cohort", "active codes status"),
    (
        "Concept PermissibleValueConcept",
        "active code definitions leaf name properties semanticType status synonyms terminology",
    ),
    (
        "ConceptAssociation ValueMeaningConcept",
        "conceptCode displayOrder longName primary terminology",
    ),
    ("ConceptSearch MapsetEntriesResult", "totalKnown"),
    ("CrosswalkStoredValue", "beginDate conceptCode endDate field value"),
    (
        "DataElement",
        (
            "alternateNames beginDate context dateCreated dateModified definition endDate "
            "latestVersionIndicator longName origin publicId referenceDocuments registrationStatus "
            "shortName valueDomain version workflowStatus"
        ),
    ),
    ("DataElementMatch", "matchedText rule score"),
    ("DataElementUse", "registrationStatuses workflowStatuses"),
    ("DatasetRelease", "date version"),
    ("DerivationValueIdentity", "beginDate endDate publicId value"),
    ("Edge", "sourceCode targetCode"),
    ("ExcludedCode", "code"),
    (
        "Form",
        (
            "beginDate classificationSchemes context dateCreated dateModified definition endDate "
            "instructions longName modules publicId registrationStatus type version workflowStatus"
        ),
    ),
    ("GraphConceptUse", "conceptCode displayOrder role"),
    ("GraphElementIdentity", "longName publicId"),
    ("GraphValueIdentity", "publicId"),
    ("Hierarchy Neighborhood", "paths"),
    ("IndexManifestResult", "terminology version"),
    (
        "Mapping",
        "targetCode targetName targetTermType targetTerminology targetTerminologyVersion type",
    ),
    ("Mapset", "active code name terminology version"),
    ("MapsetEntriesResult", "mapsetVersion"),
    ("MapsetSource", "mapset version"),
    ("MapsetStoredValue", "field value"),
    ("MatchCrosswalk", "code description"),
    (
        "MatchedRegistryItem",
        (
            "concept context evsSource itemType matchedDefinition name publicId "
            "registrationStatus version workflowStatus"
        ),
    ),
    ("Node RetiredCode", "active code leaf status terminology"),
    ("Node", "name"),
    ("PermissibleValue", "beginDate dateModified endDate publicId value"),
    ("RankedConcept", "matchedOn"),
    ("RegistryContext", "name"),
    ("RegistryReleaseResult", "generatedAt sourceDistribution"),
    ("Replacement", "action code date name"),
    ("ResolvedReleaseResult", "alternatives date version"),
    ("TerminologyResult", "release retiredStatusValue tags terminology"),
    ("ValueMeaningMatch", "rule score value"),
    ("ValueSetMember", "code inactive name"),
    ("ValueUse", "conceptCode value"),
)


SearchMode = Literal["hybrid", "bm25", "vector"]
UnresolvedConceptReason = Literal["compound_code", "missing_source", "non_ncit_source"]
Direction = Literal["out", "in", "both"]
EdgeType = Literal[
    "parent",
    "child",
    "descendant",
    "role",
    "inverse_role",
    "association",
    "inverse_association",
]

# The closed value sets of the configuration, once here like the ones above.
Profile = Literal["evs", "cadsr", "unified"]
UpstreamMode = Literal["live", "fixture"]
ReleaseChannel = Literal["monthly", "weekly"]
Transport = Literal["stdio", "streamable-http"]
HTTPAuthMode = Literal["trusted-local", "required"]
HTTPSessions = Literal["stateful", "stateless"]
ReleaseSelection = Literal["explicit", "session-held", "freshly-resolved"]
ConceptInclude = Literal["synonyms", "definitions", "properties", "semanticType"]
IndexedSearchMode = Literal["semantic", "hybrid"]
PublicSearchMode = Literal["lexical", "typeahead", IndexedSearchMode]
INDEXED_SEARCH_MODES = frozenset(get_args(IndexedSearchMode))
RetiredSelection = Literal["include", "only"]
RelationshipKind = Literal["role", "association"]
Polarity = Literal["positive", "negative"]
HierarchyDirection = Literal["parent", "child", "pathsToRoot"]
NeighborhoodKind = Literal[
    "parent", "child", "role", "association", "inverseRole", "inverseAssociation"
]
TruncationBound = Literal[
    "results", "depth", "nodes", "edges", "kind_budget", "requests", "upstream_cap", "deadline"
]
# "ssis_facade" is in the specification's closed set; this server does not emit it.
ProvenanceSource = Literal[
    "evs_rest", "evs_fhir", "evs_index", "cadsr_rest", "cadsr_export", "ssis_facade", "ssis_sparql"
]
ServedBy = Literal["live", "cache", "index", "fixture"]
DataElementInclude = Literal[
    "permissibleValues",
    "valueDomain",
    "conceptAssociations",
    "alternateNames",
    "classificationSchemes",
    "referenceDocuments",
    "dataElementConcept",
]
DataElementConceptRole = Literal["objectClass", "property", "representationTerm"]
GraphConceptRole = Literal["objectClass", "property", "valueMeaning"]
GRAPH_CONCEPT_ROLES = frozenset(get_args(GraphConceptRole))
MatchStrictness = Literal["restricted", "unrestricted"]
MatchedItemType = Literal["Concept", "ValueMeaning"]
CodeMapSource = Literal["CRDC"]
CrossDomainTerminology = Literal["ncit"]
StoredValueConfidence = Literal["asserted", "none"]
DatasetName = Literal["ncit", "ssis_ncit_graph", "ssis_cadsr_graph", "cadsr_export"]

PROFILES = frozenset(get_args(Profile))
McpToolMode = Literal["typed", "compact"]
MCP_TOOL_MODES = frozenset(get_args(McpToolMode))
ToolSearchDetail = Literal["summary", "schema"]
UPSTREAM_MODES = frozenset(get_args(UpstreamMode))
RELEASE_CHANNELS: frozenset[ReleaseChannel] = frozenset(get_args(ReleaseChannel))
TRANSPORTS = frozenset(get_args(Transport))
HTTP_SESSIONS = frozenset(get_args(HTTPSessions))
HTTP_AUTH_MODES = frozenset(get_args(HTTPAuthMode))

# The stated forms of the identifiers that go into an upstream path or query: the `patterns` of
# spec/tools.yaml, once. A test holds them equal to the specification.
TERMINOLOGY_FORM = "^[a-z][a-z0-9_]*$"
RELEASE_FORM = "^[A-Za-z0-9][A-Za-z0-9._-]*$"
NCIT_CODE_FORM = "^C[1-9][0-9]*$"
# EVS subset selection accepts one NCIt code or its documented single-star selector.
NCIT_SUBSET_FORM = r"^(?:C[1-9][0-9]*|\*)$"
REGISTRY_ID_FORM = "^[1-9][0-9]*$"
ITEM_VERSION_FORM = "^[0-9]+([.][0-9]+)?$"
NCIT_CODE_RE = re.compile(NCIT_CODE_FORM)
SEARCH_MODES = frozenset(get_args(SearchMode))
TRAVERSAL_DIRECTIONS = frozenset(get_args(Direction))
TRAVERSAL_EDGE_TYPES = frozenset(get_args(EdgeType))
MAX_SEARCH_LIMIT = 100
MAX_INDEX_SEARCH_LIMIT = 1000


def validate_identifier(value: object, pattern: str, parameter: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise InputValidationError(f"{parameter} must match {pattern}", parameter)
    return value


def release_value(value: object) -> str | None:
    """A release-form value for a declared error detail, without coercion or inference."""
    if isinstance(value, str) and re.fullmatch(RELEASE_FORM, value) is not None:
        return value
    return None


def validate_concept_code(code: object, terminology: str) -> str:
    if terminology == "ncit":
        return validate_identifier(code, NCIT_CODE_FORM, "code")
    # Keep the concept operation fixed (A7.6) without inventing a terminology's form.
    if not isinstance(code, str) or code in {"", ".", ".."}:
        raise InputValidationError(
            "code must identify one concept; use a code published by the terminology", "code"
        )
    return code


def validate_choice(value: str, choices: tuple[str, ...], parameter: str) -> None:
    if value not in choices:
        raise InputValidationError(f"{parameter} must be one of: {', '.join(choices)}", parameter)


def bounded(value: int, maximum: int, parameter: str) -> int:
    if not _is_int(value) or value < 1:
        raise InputValidationError(f"{parameter} must be a positive integer", parameter)
    return min(value, maximum)


def validate_terminology(terminology: str) -> str:
    if not isinstance(terminology, str) or not re.fullmatch(TERMINOLOGY_FORM, terminology):
        raise InputValidationError(
            "terminology must be a lowercase identifier starting with a letter", "terminology"
        )
    return terminology


def validate_expansion_options(count: int, offset: int, active_only: bool) -> int:
    count = bounded(count, 1000, "count")
    if not _is_int(offset) or offset < 0:
        raise InputValidationError("offset must be a nonnegative integer", "offset")
    if not isinstance(active_only, bool):
        raise InputValidationError("activeOnly must be boolean", "activeOnly")
    return count


def validate_channel(channel: str) -> ReleaseChannel:
    for choice in RELEASE_CHANNELS:
        if channel == choice:
            return choice
    raise InputValidationError("channel must be monthly or weekly", "channel")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_kind_budget(value: int | None) -> None:
    if value is not None and (not _is_int(value) or value < 1):
        raise InputValidationError("budget_per_kind must be a positive integer", "budget_per_kind")


def validate_ncit_code(code: str, parameter: str = "code") -> str:
    normalized = str(code or "").strip().upper()
    if not NCIT_CODE_RE.fullmatch(normalized):
        raise InputValidationError(
            "NCIt code must have the form C followed by digits with no leading zero, "
            f"not {str(code)[:40]!r}",
            parameter,
        )
    return normalized


def validate_ncit_codes(codes: Iterable[str], parameter: str = "codes") -> list[str]:
    normalized = list(dict.fromkeys(validate_ncit_code(code, parameter) for code in codes))
    if not normalized:
        raise InputValidationError("At least one NCIt code is required", parameter)
    return normalized


def validate_search(
    query: str, limit: int, mode: str, *, maximum: int = MAX_SEARCH_LIMIT
) -> tuple[str, int, str]:
    normalized_query = str(query or "").strip()
    if not normalized_query:
        raise InputValidationError("Search query must not be blank", "query")
    if not _is_int(limit) or not 1 <= limit <= maximum:
        raise InputValidationError(f"Search limit must be between 1 and {maximum}", "limit")
    normalized_mode = str(mode or "").lower()
    if normalized_mode not in SEARCH_MODES:
        allowed = ", ".join(sorted(SEARCH_MODES))
        raise InputValidationError(f"Search mode must be one of: {allowed}", "mode")
    return normalized_query, limit, normalized_mode


# URL queries must leave room for path/filter encoding. Recheck recorded EVS URL ceilings
# (HTTP 400 at 8,046 bytes) before raising this owner-approved semantic bound.
MAX_QUERY_TEXT = 1000
# Owner-approved #294 scalar-filter work bound, aligned with the query budget, not an EVS
# maximum. Re-measure real property names/values and combined encoded URLs before raising.
MAX_SEARCH_FILTER_TEXT = 1000
# Server policy for one caDSR match header, aligned with the filter bound; no measured caDSR
# maximum. Re-measure real context names and terminology scopes before raising.
MAX_HEADER_TEXT = 1000
# CDE 6148373 v1 has 1,011 code points in the July 2026 export (text SHA-256
# 0c579c0318b0d9c0e8afc23a84b07700372d3ccfd998c70941a8bd417076938e).
# 2,000 leaves room beyond that incomplete snapshot; remeasure the export before changing.
MAX_QUESTION_TEXT = 2000
# Matching/grounding carry short phrases in bodies, not documents. The owner selected
# 2,000 for those fields; review published match contracts and real inputs before raising.
MAX_MATCH_TEXT = 2000
# Dictionary metadata can contain descriptions and samples. The owner's 10,000-code-point
# allowance bounds per-field work; remeasure real dictionary fields before changing it.
MAX_DICTIONARY_TEXT = 10000
# Provisional, owner-selected D8 bound on aggregate workflow work, not vmMatch capacity.
# Existing batches hold ten; the 15.5 s observation supports caution, not a deadline
# guarantee. Remeasure representative total inputs after response times improve (#797).
MAX_SAMPLES_PER_COLUMN = 10
# Provisional, independently owner-selected D8 policy, not measured CDE Match capacity:
# vmMatch timing cannot establish it, and excluding values can affect matches. Remeasure
# representative CDE Match total inputs after response times improve (#797).
MAX_PERMISSIBLE_VALUES_PER_ENTITY = 10
# Validation builds one error, of about 400 bytes, for each wrong entry of an argument. The longest
# real list is 650 codes. Remeasure the memory of a refused call before raising this.
MAX_ARGUMENT_ENTRIES = 1000
# EVS rejected an 8,046-byte target; 7,000 is its existing conservative batch budget.
# For caDSR this is server policy, not measured capacity. Recheck encoded routes before raising.
MAX_TEXT_TARGET_BYTES = 7000

# The longest recorded code has 47 characters. Identifiers reach upstream paths, answers and the
# audit record, so bound them well above that; recheck published codes before lowering this.
MAX_IDENTIFIER_TEXT = 256
_IDENTIFIERS = frozenset(
    {
        "code",
        "codes",
        "commons",
        "conceptCode",
        "dataElementId",
        "mapsetCode",
        "permissibleValueId",
        "publicId",
        "release",
        "targetTerminology",
        "terminology",
        "terminologyScope",
        "valueSet",
        "version",
    }
)

TEXT_LIMITS = {
    "query": MAX_QUERY_TEXT,
    "property": MAX_SEARCH_FILTER_TEXT,
    "propertyValue": MAX_SEARCH_FILTER_TEXT,
    "subset": MAX_SEARCH_FILTER_TEXT,
    "questionText": MAX_QUESTION_TEXT,
    "text": MAX_MATCH_TEXT,
    "entities.name": MAX_MATCH_TEXT,
    "entities.userTip": MAX_MATCH_TEXT,
    "entities.permissibleValues": MAX_MATCH_TEXT,
    "values": MAX_MATCH_TEXT,
    "filters.context": MAX_HEADER_TEXT,
    "filters.workflowStatus": MAX_HEADER_TEXT,
    "filters.registrationStatus": MAX_HEADER_TEXT,
    "filters.valueDomainType": MAX_HEADER_TEXT,
    "columns.name": MAX_DICTIONARY_TEXT,
    "columns.description": MAX_DICTIONARY_TEXT,
    "columns.sampleValues": MAX_DICTIONARY_TEXT,
}

LIST_LIMITS = {
    "columns.sampleValues": MAX_SAMPLES_PER_COLUMN,
    "entities.permissibleValues": MAX_PERMISSIBLE_VALUES_PER_ENTITY,
}


def text_limit_description() -> str:
    """The refusal contract shared by handler descriptions, without duplicating limits."""
    return (
        "Text beyond inputSchema maxLength is invalid_request before upstream/index work, "
        "never shortened. URL-carried text also has a separate "
        f"{MAX_TEXT_TARGET_BYTES:,}-byte encoded-target ceiling including filters and pins; "
        "for caDSR it is conservative server policy, not measured capacity."
    )


def validate_input_sizes(value: object, path: str = "") -> None:
    """Validate caller text and nested list sizes once, without changing their content."""
    if isinstance(value, dict):
        for key, item in value.items():
            validate_input_sizes(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        _list_length(len(value), path)
        for item in value:
            validate_input_sizes(item, path)
    elif isinstance(value, str):
        _text_length(value, path)


type _Place = tuple[_Place, str] | None


def validate_entry_counts(arguments: object, prefix: str = "") -> None:
    """Refuse an oversized list or object before schema validation reports on every entry."""
    # Names can be as long as the request: join them for a refusal only, never per entry.
    waiting: list[tuple[object, _Place]] = [(arguments, (None, prefix) if prefix else None)]
    while waiting:
        value, place = waiting.pop()
        if isinstance(value, dict | list) and len(value) > MAX_ARGUMENT_ENTRIES:
            raise InputValidationError(
                f"Use at most {MAX_ARGUMENT_ENTRIES:,} entries in one list or object",
                _joined(place) or "arguments",
            )
        waiting.extend(_entries(value, place))


def _entries(value: object, place: _Place) -> list[tuple[object, _Place]]:
    if isinstance(value, dict):
        return [(item, (place, str(name))) for name, item in value.items()]
    return [(item, place) for item in value] if isinstance(value, list) else []


def _joined(place: _Place) -> str:
    names: list[str] = []
    while place is not None:
        place, name = place
        names.append(name)
    return ".".join(reversed(names))


def _list_length(size: int, path: str) -> None:
    maximum = LIST_LIMITS.get(path)
    if maximum is not None and size > maximum:
        raise InputValidationError(f"Use at most {maximum} items; never truncated", path)


def identifier_limit(path: str) -> int | None:
    return MAX_IDENTIFIER_TEXT if path.rpartition(".")[2] in _IDENTIFIERS else None


def _text_length(value: str, path: str) -> None:
    maximum = TEXT_LIMITS.get(path) or identifier_limit(path)
    if maximum is not None and len(value) > maximum:
        raise InputValidationError(
            f"Use at most {maximum} Unicode code points; never shortened", path
        )
    if re.search("[\ud800-\udfff]", value):
        # Half of a surrogate pair is not a character, and no upstream request can carry it.
        raise InputValidationError("Use valid Unicode text; it holds half of a pair", path)


def search_target_parameter(query: str | None, query_parameter: str = "query") -> str:
    """Attribute the combined target ceiling to supplied query text, else the required value."""
    return query_parameter if query is not None else "propertyValue"


def validate_text_target(url: str, parameter: str) -> None:
    """Bound the actual encoded path/query, never the unencoded caller text."""
    parts = urlsplit(url)
    # The request builder already percent-encoded this ASCII target, so bytes == characters.
    size = len(parts.path + ("?" + parts.query if parts.query else ""))
    if size > MAX_TEXT_TARGET_BYTES:
        raise InputValidationError(
            f"Encoded request target is {size} bytes; use at most {MAX_TEXT_TARGET_BYTES} bytes",
            parameter,
        )


def _validate_limits(codes: list[str], max_depth: int, max_nodes: int, max_edges: int) -> None:
    if not _is_int(max_depth) or max_depth < 0:
        raise InputValidationError("max_depth must be a non-negative integer", "max_depth")
    for field, value in (("max_nodes", max_nodes), ("max_edges", max_edges)):
        if not _is_int(value) or value < 1:
            raise InputValidationError(f"{field} must be a positive integer", field)
    node_limit = min(max_nodes, HARD_MAX_NODES)
    if len(codes) > node_limit:
        raise InputValidationError(
            f"{len(codes)} start codes exceed the node limit of {node_limit} "
            f"(max_nodes, at most {HARD_MAX_NODES})",
            "start_codes",
        )


def _normalize_edge_types(edge_types: Iterable[str] | None) -> list[str] | None:
    if not edge_types:
        return None
    normalized = list(
        dict.fromkeys(str(edge_type or "").strip().lower() for edge_type in edge_types)
    )
    if not TRAVERSAL_EDGE_TYPES.issuperset(normalized):
        allowed = ", ".join(sorted(TRAVERSAL_EDGE_TYPES))
        raise InputValidationError(f"Edge type must be one of: {allowed}", "edge_types")
    return normalized


def _normalize_relationship_names(names: Iterable[str] | None) -> list[str] | None:
    if not names:
        return None
    normalized = list(dict.fromkeys(str(name or "").strip() for name in names))
    if "" in normalized:
        raise InputValidationError("Relationship names must not be blank", "relationship_names")
    return normalized


def validate_traversal(
    start_codes: Iterable[str],
    direction: str,
    max_depth: int,
    max_nodes: int,
    max_edges: int,
    edge_types: Iterable[str] | None,
    relationship_names: Iterable[str] | None = None,
) -> tuple[list[str], str, list[str] | None, list[str] | None]:
    codes = validate_ncit_codes(start_codes, "start_codes")
    normalized_direction = str(direction or "").lower()
    if normalized_direction not in TRAVERSAL_DIRECTIONS:
        allowed = ", ".join(sorted(TRAVERSAL_DIRECTIONS))
        raise InputValidationError(f"Traversal direction must be one of: {allowed}", "direction")
    _validate_limits(codes, max_depth, max_nodes, max_edges)
    return (
        codes,
        normalized_direction,
        _normalize_edge_types(edge_types),
        _normalize_relationship_names(relationship_names),
    )
