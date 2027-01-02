"""Serialized tool records, distinct from the index's stored dataclasses.

These dependency-free declarations describe the existing wire names and omitted keys.
The MCP adapter generates their JSON schemas using the SDK's schema machinery.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

from .errors import ErrorCode
from .validation import (
    DataElementConceptRole,
    DatasetName,
    EdgeType,
    ErrorDetailKey,
    GraphConceptRole,
    IndexProvenanceSource,
    IndexServedBy,
    MatchedItemType,
    Polarity,
    ProvenanceSource,
    RedirectTarget,
    RelationshipKind,
    ReleaseChannel,
    SearchMode,
    ServedBy,
    StoredValueConfidence,
    TruncationBound,
    UnresolvedConceptReason,
)


class ErrorRecord(TypedDict):
    code: ErrorCode
    message: str
    correlationId: str
    details: NotRequired[dict[str, object]]


class ErrorResult(TypedDict):
    error: ErrorRecord


class CheckedErrorDetails(TypedDict):
    redirectTarget: NotRequired[RedirectTarget]
    windowMs: NotRequired[int]  # noqa: V107 - consumed by the MCP error schema
    withheld: NotRequired[list[ErrorDetailKey]]


class CodeMapValue(TypedDict):
    value: str
    conceptCode: NotRequired[str]
    beginDate: NotRequired[str | None]
    endDate: NotRequired[str | None]


class CodeMapIdentity(TypedDict):
    publicId: str
    version: str


class CodeMap(TypedDict):
    dataElement: CodeMapIdentity
    crdcName: NotRequired[str | None]
    usedBy: list[str]
    valueLevelBinding: bool
    coverage: int
    values: list[CodeMapValue]
    provenance: Provenance


class CodeMapsResult(TypedDict):
    codeMaps: list[CodeMap]
    nextCursor: NotRequired[str]
    provenance: NotRequired[Provenance]


class CodeMapResource(CodeMapsResult):
    truncation: NotRequired[Truncation]


class DataElementMatch(TypedDict):
    entity: str
    dataElement: DataElement
    score: int | float
    rule: str
    matchedText: str


class DataElementMatches(TypedDict):
    matches: list[DataElementMatch]
    warning: NotRequired[str]
    provenance: NotRequired[Provenance]


class MatchedRegistryItem(TypedDict):
    itemType: MatchedItemType
    publicId: str
    version: str
    name: str
    concept: NotRequired[str]
    evsSource: NotRequired[str]
    matchedDefinition: NotRequired[str]
    context: str
    workflowStatus: str
    registrationStatus: NotRequired[str]
    provenance: Provenance


class MatchCrosswalk(TypedDict):
    code: str
    description: str


class ValueMeaningMatch(TypedDict):
    value: str
    item: MatchedRegistryItem
    rule: str
    score: NotRequired[int | float]
    crosswalk: NotRequired[MatchCrosswalk]


class ValueMeaningMatches(TypedDict):
    matches: list[ValueMeaningMatch]
    warning: NotRequired[str]
    provenance: NotRequired[Provenance]


class ReleaseReference(TypedDict):
    terminology: str
    identifier: str
    date: NotRequired[str]


class RegistryReference(TypedDict):
    registry: Literal["cadsr"]


class _ProvenanceFields(TypedDict):
    source: ProvenanceSource
    servedBy: ServedBy
    retrievedAt: str
    correlationId: str
    sourceUri: NotRequired[str]
    upstream: NotRequired[dict[str, Any]]
    attribution: NotRequired[str]
    registry: NotRequired[RegistryReference]
    graphs: NotRequired[list[GraphReference]]
    archive: NotRequired[str]
    member: NotRequired[str]
    sha256: NotRequired[str]


class Provenance(_ProvenanceFields):
    release: ReleaseReference | RegistryReference


class GraphProvenance(_ProvenanceFields):
    release: NotRequired[ReleaseReference]


class IndexedConceptProvenance(TypedDict):
    """An indexed concept may omit an unusable stored retrieval time."""

    source: IndexProvenanceSource
    servedBy: IndexServedBy
    retrievedAt: NotRequired[str]
    correlationId: str
    sourceUri: NotRequired[str]
    upstream: NotRequired[dict[str, object]]
    attribution: NotRequired[str]
    registry: NotRequired[RegistryReference]
    graphs: NotRequired[list[GraphReference]]
    archive: NotRequired[str]
    member: NotRequired[str]
    sha256: NotRequired[str]
    release: ReleaseReference | RegistryReference


type ConceptProvenance = Provenance | IndexedConceptProvenance


class Mapset(TypedDict):
    code: str
    name: str
    version: str
    active: NotRequired[bool]
    terminology: NotRequired[str]
    provenance: _ProvenanceFields


class MapsetsResult(TypedDict):
    mapsets: list[Mapset]  # noqa: V107 - consumed by the MCP output schema
    provenance: NotRequired[_ProvenanceFields]


class MapsetEntry(TypedDict):
    """The server's required field; the remaining keys come from EVS."""

    provenance: _ProvenanceFields


class MapsetEntriesResult(TypedDict):
    mapsetCode: str  # noqa: V107 - consumed by the MCP output schema
    mapsetVersion: str  # noqa: V107 - consumed by the MCP output schema
    entries: list[MapsetEntry]
    totalKnown: NotRequired[int]
    nextCursor: NotRequired[str]
    provenance: NotRequired[_ProvenanceFields]


class GraphReference(TypedDict):
    graph: str
    date: str
    version: NotRequired[str]


class Relationship(TypedDict):
    kind: str
    name: str
    code: NotRequired[str]


class TraversalProvenance(Provenance):
    depth: int
    relationship: NotRequired[Relationship]
    direction: NotRequired[Literal["in", "out"]]
    polarity: NotRequired[Polarity]
    group: NotRequired[Any]
    defining: NotRequired[Any]
    qualifiers: NotRequired[Any]
    evidence: NotRequired[Any]


class ClosedRecord(TypedDict):
    """A record the server builds whole, so it refuses undeclared keys; upstream ones stay open."""

    # Pydantic reads this class attribute; the core package cannot import its ConfigDict.
    __pydantic_config__ = {"extra": "forbid"}  # noqa: RUF012  # pyright: ignore[reportGeneralTypeIssues]


class Untruncated(ClosedRecord):
    occurred: Literal[False]


class Truncated(TypedDict):
    occurred: Literal[True]
    bound: TruncationBound
    limit: int
    reached: int
    omitted: int
    exact: bool
    perKind: NotRequired[dict[str, Truncation]]
    perHop: NotRequired[
        dict[Literal["dataElements", "permissibleValues", "storedValues"], Truncation]
    ]


type Truncation = Untruncated | Truncated


class Fallback(TypedDict):
    reason: Literal["upstream_unavailable"]
    message: str


class ConceptResult(TypedDict):
    code: str
    preferred_name: str
    source_vocabulary: str
    terminology: str
    active: NotRequired[bool]
    status: NotRequired[str]
    statuses: NotRequired[list[str]]
    evidence: dict[str, Any]
    provenance: ConceptProvenance
    fallback: NotRequired[Fallback]
    warning: NotRequired[str]


class RegistryReleaseResult(TypedDict):
    published: Literal[False]
    generatedAt: str
    sourceDistribution: str
    provenance: NotRequired[Provenance]


class RegistryItemIdentity(TypedDict):
    publicId: str
    version: str
    longName: str


class APIConcept(TypedDict):
    conceptCode: str
    longName: NotRequired[str | None]
    terminology: NotRequired[str | None]


class ValueMeaningConcept(APIConcept):
    primary: bool
    displayOrder: NotRequired[int]


class CitedItem(RegistryItemIdentity):
    dateModified: NotRequired[str | None]
    beginDate: NotRequired[str | None]
    endDate: NotRequired[str | None]


class DataElementConcept(CitedItem):
    objectClass: CitedItem
    property: CitedItem


class ValueMeaning(CitedItem):
    concepts: list[ValueMeaningConcept]


class PermissibleValue(TypedDict):
    publicId: str
    value: str
    valueMeaning: ValueMeaning
    provenance: Provenance
    dateModified: NotRequired[str | None]
    beginDate: NotRequired[str | None]
    endDate: NotRequired[str | None]


class ClassificationScheme(CitedItem):
    context: str
    items: list[CitedItem]
    provenance: Provenance


class ConceptAssociation(ValueMeaningConcept):
    role: DataElementConceptRole


class Form(RegistryItemIdentity):
    definition: NotRequired[str | None]
    type: NotRequired[str | None]
    beginDate: NotRequired[str | None]
    endDate: NotRequired[str | None]
    context: NotRequired[str | None]
    workflowStatus: str
    registrationStatus: str
    dateCreated: NotRequired[str | None]
    dateModified: NotRequired[str | None]
    provenance: Provenance
    instructions: NotRequired[list[dict[str, Any]]]
    classificationSchemes: NotRequired[list[dict[str, Any]]]
    modules: NotRequired[list[dict[str, Any]]]


class DataElement(RegistryItemIdentity):
    definition: NotRequired[str | None]
    shortName: NotRequired[str | None]
    latestVersionIndicator: NotRequired[str | None]
    beginDate: NotRequired[str | None]
    endDate: NotRequired[str | None]
    origin: NotRequired[str | None]
    context: NotRequired[str | None]
    workflowStatus: str
    registrationStatus: str
    dateCreated: NotRequired[str | None]
    dateModified: NotRequired[str | None]
    provenance: Provenance
    permissibleValues: NotRequired[list[PermissibleValue]]
    valueDomain: NotRequired[dict[str, Any]]
    conceptAssociations: NotRequired[list[ConceptAssociation]]
    alternateNames: NotRequired[list[dict[str, Any]]]
    classificationSchemes: NotRequired[list[ClassificationScheme]]
    referenceDocuments: NotRequired[list[dict[str, Any]]]
    dataElementConcept: NotRequired[DataElementConcept]


class RegistryContext(TypedDict):
    name: str
    provenance: Provenance


class ContextsResult(TypedDict):
    contexts: list[RegistryContext]
    nextCursor: NotRequired[str]
    provenance: NotRequired[Provenance]


class ClassificationSchemesResult(TypedDict):
    classificationSchemes: list[ClassificationScheme]
    nextCursor: NotRequired[str]
    provenance: NotRequired[Provenance]


class _ConceptFields(TypedDict):
    code: str
    terminology: str
    name: str
    active: bool
    status: NotRequired[str]
    statuses: NotRequired[list[str]]
    leaf: NotRequired[bool]
    warning: NotRequired[str]
    synonyms: NotRequired[list[dict[str, Any]]]
    definitions: NotRequired[list[dict[str, Any]]]
    properties: NotRequired[list[dict[str, Any]]]
    semanticType: NotRequired[list[str]]


class Concept(_ConceptFields):
    provenance: Provenance


class IndexedConcept(_ConceptFields):
    provenance: IndexedConceptProvenance


class ConceptBatch(TypedDict):
    concepts: list[Concept]
    missing: list[str]
    provenance: NotRequired[Provenance]


class GraphElementIdentity(TypedDict):
    publicId: str
    longName: NotRequired[str]


class GraphValueIdentity(TypedDict):
    publicId: str


class GraphConceptUse(TypedDict):
    role: GraphConceptRole
    conceptCode: str
    displayOrder: NotRequired[int]


class DataElementUse(TypedDict):
    dataElement: GraphElementIdentity
    roles: list[GraphConceptUse]
    workflowStatuses: NotRequired[list[str]]
    registrationStatuses: NotRequired[list[str]]
    provenance: GraphProvenance


class ValueUse(TypedDict):
    dataElement: GraphValueIdentity
    value: str
    conceptCode: str
    conceptTerminology: Literal["ncit"]
    provenance: GraphProvenance


class DataElementUses(TypedDict):
    dataElements: list[DataElementUse]
    permissibleValues: NotRequired[list[ValueUse]]
    truncation: Truncation
    nextCursor: NotRequired[str]
    provenance: NotRequired[GraphProvenance]


class PermissibleValueIdentity(TypedDict):
    dataElement: CodeMapIdentity
    value: str


class DerivationValueIdentity(TypedDict):
    publicId: str
    value: str
    beginDate: NotRequired[str | None]
    endDate: NotRequired[str | None]


class PermissibleValueDerivation(TypedDict):
    permissibleValue: DerivationValueIdentity
    valueMeaning: CodeMapIdentity
    concepts: list[ValueMeaningConcept]


class PermissibleValueConcept(Concept):
    """Pinned EVS concept; upstream.cadsr retains the producing API item's provenance."""

    permissibleValue: PermissibleValueIdentity
    derivations: list[PermissibleValueDerivation]


class UnresolvedPermissibleValueConcept(TypedDict):
    conceptReference: APIConcept
    unresolvedReason: UnresolvedConceptReason
    permissibleValue: PermissibleValueIdentity
    derivations: list[PermissibleValueDerivation]
    provenance: Provenance


class MapsetSource(TypedDict):
    mapset: str
    version: str


class CrosswalkSource(TypedDict):
    crosswalk: Literal["CRDC"]
    dataElement: CodeMapIdentity


class _StoredValue(TypedDict):
    value: str
    field: str
    provenance: Provenance


class MapsetStoredValue(_StoredValue):
    source: MapsetSource


class CrosswalkStoredValue(_StoredValue):
    source: CrosswalkSource
    conceptCode: str
    beginDate: NotRequired[str | None]
    endDate: NotRequired[str | None]


type StoredValue = MapsetStoredValue | CrosswalkStoredValue


class StoredValueEvidence(TypedDict):
    sources: list[MapsetSource | CrosswalkSource]
    valueLevelBinding: bool
    coverage: int


class StoredValuesResult(TypedDict):
    storedValues: list[StoredValue]
    confidence: StoredValueConfidence
    evidence: StoredValueEvidence
    provenance: NotRequired[Provenance]


class GroundedValue(TypedDict):
    concept: Concept
    dataElements: list[DataElementUse]
    permissibleValues: list[ValueUse]
    storedValues: NotRequired[list[StoredValue]]
    provenance: GraphProvenance
    truncation: Truncation


class ExcludedCode(TypedDict):
    code: str
    terminology: str
    edge: Edge
    provenance: TraversalProvenance


class Cohort(TypedDict):
    active: bool
    status: NotRequired[str]
    codes: list[str]
    excluded: list[ExcludedCode]
    edges: list[Edge]
    truncation: Truncation
    provenance: Provenance


class HarmonizedColumn(TypedDict):
    name: str
    matches: list[DataElementMatch]
    permissibleValueAlignment: list[ValueMeaningMatch]


class HarmonizedDictionary(TypedDict):
    columns: list[HarmonizedColumn]
    unmatched: list[str]
    warning: NotRequired[str]
    provenance: Provenance


class DatasetRelease(TypedDict):
    name: DatasetName
    version: NotRequired[str]
    date: str
    provenance: Provenance


class ReleaseAlignment(TypedDict):
    datasets: list[DatasetRelease]
    intervalDays: int
    warning: NotRequired[str]


class Replacement(TypedDict):
    code: str
    terminology: str
    name: str
    action: NotRequired[str]
    date: NotRequired[str]
    provenance: Provenance


class RetiredCode(TypedDict):
    code: str
    terminology: str
    active: bool
    status: NotRequired[str]
    leaf: NotRequired[bool]
    replacements: list[Replacement]
    provenance: Provenance


class Subset(TypedDict):
    code: str
    terminology: str
    name: str
    provenance: Provenance


class SubsetsResult(TypedDict):
    subsets: list[Subset]
    provenance: NotRequired[Provenance]


class ValueSetMember(TypedDict):
    code: str
    terminology: str
    name: str
    inactive: NotRequired[Literal[True]]
    provenance: Provenance


class ValueSetExpansion(TypedDict):
    members: list[ValueSetMember]
    total: int
    truncation: Truncation
    provenance: NotRequired[Provenance]


class Mapping(TypedDict):
    targetCode: str
    targetTerminology: str
    targetName: str
    type: str
    targetTermType: NotRequired[str]
    targetTerminologyVersion: NotRequired[str]
    provenance: Provenance


class MappingsResult(TypedDict):
    mappings: list[Mapping]
    provenance: NotRequired[Provenance]


class CatalogueRelationship(TypedDict):
    code: str
    terminology: str
    name: str
    kind: RelationshipKind
    polarity: Polarity
    provenance: Provenance


class RelationshipsResult(TypedDict):
    relationships: list[CatalogueRelationship]
    provenance: NotRequired[Provenance]


class RankedConcept(TypedDict):
    concept: Concept | IndexedConcept
    score: NotRequired[float]
    matchedOn: NotRequired[str]


class ConceptSearch(TypedDict):
    results: list[RankedConcept]
    totalKnown: int
    nextCursor: NotRequired[str]
    provenance: NotRequired[Provenance]


class Node(TypedDict):
    code: str
    terminology: str
    name: str
    active: bool
    status: NotRequired[str]
    leaf: NotRequired[bool]
    provenance: TraversalProvenance


class Edge(TypedDict):
    sourceCode: str
    sourceTerminology: str
    targetCode: str
    targetTerminology: str
    provenance: TraversalProvenance


class Hierarchy(TypedDict):
    nodes: list[Node]
    truncation: Truncation
    provenance: NotRequired[Provenance]
    paths: NotRequired[list[list[str]]]
    nextCursor: NotRequired[str]


class Neighborhood(Hierarchy):
    edges: list[Edge]


class SearchHit(TypedDict):
    concept: ConceptResult
    score: float
    rank: int
    score_components: dict[str, float]


class SearchResult(TypedDict):
    query: str
    mode: SearchMode
    hits: list[SearchHit]
    truncation: Truncation
    provenance: NotRequired[Provenance]


class TraversalNode(TypedDict):
    code: str
    preferred_name: NotRequired[str]
    terminology: str
    source_vocabulary: str
    provenance: TraversalProvenance


class TraversalEdge(TypedDict):
    source_code: str
    target_code: str
    edge_type: EdgeType
    relationship_name: NotRequired[str]
    target_name: NotRequired[str]
    source_name: NotRequired[str]
    provenance: TraversalProvenance


class TraversalResult(TypedDict):
    start_codes: list[str]
    nodes: list[TraversalNode]
    edges: list[TraversalEdge]
    truncation: Truncation
    max_depth: int
    max_nodes: int
    max_edges: int


class ReleaseFields(TypedDict):
    terminology: str
    version: str
    date: str | None


class ReleaseSelectionRecord(ReleaseFields):
    channel: NotRequired[ReleaseChannel]


class SelectedRelease(ReleaseFields):
    channel: ReleaseChannel


class ResolvedReleaseResult(ReleaseSelectionRecord):
    alternatives: list[str]
    provenance: Provenance


class TerminologyResult(TypedDict):
    terminology: str
    release: str
    tags: NotRequired[dict[str, str]]
    retiredStatusValue: NotRequired[str]
    provenance: Provenance


class TerminologiesResult(TypedDict):
    terminologies: list[TerminologyResult]


class IndexManifestResult(TypedDict):
    terminology: str
    version: str
    concepts: int
    embedding: dict[str, Any]
    builtAt: str
    provenance: Provenance


class EmbeddingStatus(TypedDict):
    provider: str
    model: str
    active_index_compatible: bool


class ReleaseResult(TypedDict):
    # EVS owns the API-version payload; its fields pass through without reinterpretation.
    evs_api: dict[str, Any]
    selected_release: SelectedRelease | ErrorResult
    active_index: IndexManifestResult | None
    embedding: EmbeddingStatus
    provenance: NotRequired[Provenance]
