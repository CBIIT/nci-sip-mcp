"""Shared data models.

The MCP layer returns dictionaries produced from these dataclasses. Keeping the
core models dependency-free makes the indexing and EVS behavior easy to test
without importing the optional `mcp` package.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Any

from .errors import PlatformError, call_correlation_id
from .results import ConceptProvenance, ReleaseReference, _ProvenanceFields
from .validation import ConceptStage, Polarity, ProvenanceSource, ServedBy

_fixture_upstream: ContextVar[bool] = ContextVar("fixture_upstream", default=False)
_STAGE_STATUS_PRIORITY: tuple[tuple[str, ConceptStage], ...] = (
    ("Retired_Concept", "retired"),
    ("Obsolete_Concept", "obsolete"),
    ("Deprecated_Concept", "deprecated"),
)


@contextmanager
def upstream_provenance(*, fixture: bool) -> Iterator[None]:
    """Keep upstream mode local to one invocation; nested calls restore their caller's mode."""

    token = _fixture_upstream.set(fixture)
    try:
        yield
    finally:
        _fixture_upstream.reset(token)


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProvenanceEnvelope[Release: dict[str, str] | None = dict[str, str]]:
    """The provenance record of one returned item (A4.4), field for field.

    Index items carry neither `source_uri` nor `upstream`. Upstream answers retain their source
    facts when cached; `upstream` describes the item or the resource actually read, even when
    a filter leaves no items, and is absent when the answer supplied no origin (A4.3).
    Release is required by default. EVS mapset provenance and Shared SI graph provenance
    without a published NCIt version omit it (A4.1).
    """

    release: Release
    source: ProvenanceSource
    served_by: ServedBy
    retrieved_at: str
    correlation_id: str
    source_uri: str | None = None
    upstream: dict[str, Any] | None = None
    attribution: str | None = None
    # The release archive, member and SHA-256 of a record built from the EVS file server.
    origin: dict[str, str] | None = None

    def without_release(self) -> _ProvenanceFields:
        data: _ProvenanceFields = {
            "source": self.source,
            "servedBy": "fixture"
            if self.served_by == "live" and _fixture_upstream.get()
            else self.served_by,
            "retrievedAt": self.retrieved_at,
            "correlationId": self.correlation_id,
        }
        if self.source_uri:
            data["sourceUri"] = self.source_uri
        if self.upstream:
            data["upstream"] = self.upstream
        if self.attribution:
            data["attribution"] = self.attribution
        return data

    def to_dict(self) -> dict[str, Any]:
        data = dict(self.without_release()) | (self.origin or {})
        if self.release is not None:
            data["release"] = self.release
        return data


def live_provenance(
    release: dict[str, str] | None,
    source: ProvenanceSource,
    *,
    uri: str | None = None,
    upstream: dict[str, object] | None = None,
    attribution: str | None = None,
) -> dict[str, Any]:
    """The provenance of an item read from the configured upstream in this call (A4.4).

    The retrieval time and correlation id are the server's own; everything else is carried
    forward from the call or from what upstream supplied, and a missing one stays missing.
    The registry's upstream mode makes servedBy fixture or live; index/cache labels are unchanged.
    An unpinned graph or mapset passes None and omits release entirely.
    """

    return live_provenance_envelope(
        release, source, uri=uri, upstream=upstream, attribution=attribution
    ).to_dict()


def live_provenance_envelope(
    release: dict[str, str] | None,
    source: ProvenanceSource,
    *,
    uri: str | None = None,
    upstream: dict[str, object] | None = None,
    attribution: str | None = None,
) -> ProvenanceEnvelope[dict[str, str] | None]:
    return ProvenanceEnvelope(
        release=release,
        source=source,
        served_by="live",
        retrieved_at=utc_now_iso(),
        correlation_id=call_correlation_id(),
        source_uri=uri,
        upstream=upstream,
        attribution=attribution,
    )


def attribution_of(raw: dict[str, Any], surface: str, key: str = "licenseText") -> str | None:
    """The licence or attribution text upstream sent with an item (A7.3), or None.

    The text is passed through as sent: the server keeps no licence text of its own, so an item
    upstream sent none for has none. Text of another type is a malformed response, not coerced.
    """

    text = raw.get(key)
    if text is not None and not isinstance(text, str):
        raise PlatformError(
            "upstream_unavailable",
            f"The {surface} licence text is malformed. Ask the provider to correct it.",
            surface=surface,
        )
    return text or None


def with_attribution(
    provenance: dict[str, Any], raw: dict[str, Any], surface: str, key: str = "licenseText"
) -> dict[str, Any]:
    """A provenance record shared by several items, with the licence text this item carries."""

    text = attribution_of(raw, surface, key)
    return provenance | {"attribution": text} if text else provenance


@dataclass(frozen=True, slots=True, kw_only=True)
class TraversalProvenance(ProvenanceEnvelope):
    """The provenance of an item reached by traversal (A4.2).

    The concept asked about has depth 0 and no relationship, direction or polarity.
    """

    depth: int
    relationship: dict[str, str] | None = None
    direction: str | None = None
    polarity: Polarity | None = None
    group: Any = None
    defining: Any = None
    qualifiers: Any = None
    evidence: Any = None

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["depth"] = self.depth
        how_reached = {
            "relationship": self.relationship,
            "direction": self.direction,
            "polarity": self.polarity,
            "group": self.group,
            "defining": self.defining,
            "qualifiers": self.qualifiers,
            "evidence": self.evidence,
        }
        return data | {name: value for name, value in how_reached.items() if value is not None}


@dataclass(frozen=True, slots=True)
class Truncation:
    """The truncation record of a bounded result (A5.4).

    When a bound was reached `omitted` is always a number, and `exact` is False where it is
    only a lower bound or an estimate.
    """

    occurred: bool
    bound: str | None = None
    limit: int | None = None
    reached: int | None = None
    omitted: int | None = None
    exact: bool | None = None
    per_kind: dict[str, Truncation] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = {
            "occurred": self.occurred,
            "bound": self.bound,
            "limit": self.limit,
            "reached": self.reached,
            "omitted": self.omitted,
            "exact": self.exact,
        }
        if self.per_kind is not None:
            data["perKind"] = {kind: record.to_dict() for kind, record in self.per_kind.items()}
        return {key: value for key, value in data.items() if value is not None}


def results_cut(
    count: int, limit: int, *, exact: bool = False, skipped: bool = False
) -> dict[str, Any]:
    """The truncation record of a list cut at `limit` results (A5.4); `skipped` marks a cut even
    when nothing is left over, for a list that was itself assembled from a bounded read."""

    if count <= limit and not skipped:
        return {"occurred": False}
    return Truncation(
        occurred=True,
        bound="results",
        limit=limit,
        reached=limit,
        omitted=max(0, count - limit),
        exact=exact,
    ).to_dict()


# The surface and the way of serving that each stored `source` stands for.
_ORIGINS: dict[str, tuple[ProvenanceSource, ServedBy]] = {
    "live_evs": ("evs_rest", "live"),
    "active_cache": ("evs_index", "index"),
}


def release_ref(terminology: str, identifier: str, date: str | None) -> dict[str, str]:
    """The terminology release reference; a date the supplying surface gave none is left out."""

    ref = {"terminology": terminology, "identifier": identifier}
    return ref | {"date": date} if date else ref


def upstream_origin(raw: dict[str, Any]) -> dict[str, Any]:
    """What EVS REST says of an item's origin, under its own names: its terminology and version."""

    return {key: raw[key] for key in ("terminology", "version") if key in raw}


@dataclass(frozen=True, slots=True)
class NcitConcept:
    code: str
    preferred_name: str
    source_vocabulary: str
    terminology: str
    release_version: str
    release_date: str | None
    retrieved_at: str | None
    source: str
    evidence: dict[str, object] = field(default_factory=dict)
    raw: dict[str, object] = field(default_factory=dict)
    origin: dict[str, str] | None = None

    def provenance(self, source_uri: str | None) -> ConceptProvenance:
        surface, served_by = _ORIGINS[self.source]
        served_by = "fixture" if served_by == "live" and _fixture_upstream.get() else served_by
        data: ConceptProvenance = {
            "release": self._release_reference(),
            "source": surface,
            "servedBy": served_by,
            "correlationId": call_correlation_id(),
        }
        self._set_provenance_fields(data, source_uri, served_by)
        self._set_provenance_origins(data, served_by)
        return data

    def _release_reference(self) -> ReleaseReference:
        data: ReleaseReference = {
            "terminology": self.terminology,
            "identifier": self.release_version,
        }
        if self.release_date:
            data["date"] = self.release_date
        return data

    def _set_provenance_fields(
        self, data: ConceptProvenance, source_uri: str | None, served_by: str
    ) -> None:
        if self.retrieved_at is not None and self.retrieved_at.strip():
            data["retrievedAt"] = self.retrieved_at
        if source_uri and served_by != "index":
            data["sourceUri"] = source_uri

    def _set_provenance_origins(self, data: ConceptProvenance, served_by: str) -> None:
        upstream = upstream_origin(self.raw) if served_by != "index" else {}
        if upstream:
            data["upstream"] = upstream
        if self.origin:
            if "archive" in self.origin:
                data["archive"] = self.origin["archive"]
            if "member" in self.origin:
                data["member"] = self.origin["member"]
            if "sha256" in self.origin:
                data["sha256"] = self.origin["sha256"]

    def to_dict(self, source_uri: str | None, include_raw: bool = False) -> dict[str, Any]:
        """The concept as an item of a result: its provenance replaces the release fields.

        Only the full EVS payload requires `include_raw`, not the published status.
        """

        data = {
            "code": self.code,
            "preferred_name": self.preferred_name,
            "source_vocabulary": self.source_vocabulary,
            "terminology": self.terminology,
            "evidence": self.evidence,
            "provenance": self.provenance(source_uri),
        }
        if isinstance(self.raw.get("active"), bool):
            data["active"] = self.raw["active"]
        data |= status_fields(self.raw)
        data |= stage_fields(self.raw)
        if self.warning is not None:
            data["warning"] = self.warning
        return data | {"raw": self.raw} if include_raw else data

    @property
    def warning(self) -> str | None:
        if self.retrieved_at is None or not self.retrieved_at.strip():
            return (
                "The stored retrieval time is missing, blank, or invalid; no time was substituted."
            )
        return None


def status_fields(raw: Mapping[str, object]) -> dict[str, str | list[str]]:
    """`status` as EVS or a file gives one; with two or more file values, `statuses` alone.

    Choosing one of several values would invent a status, so `status` is then absent (#1475).
    """
    status = raw.get("conceptStatus")
    if isinstance(status, str) and status:
        return {"status": status}
    match raw.get("statuses"):
        case [str(only)]:
            return {"status": only}
        case [str(), str(), *_] as statuses:
            return {"statuses": [str(value) for value in statuses]}
        case _:
            return {}


def stage_fields(raw: Mapping[str, object]) -> dict[str, ConceptStage]:
    """Classify a concept without changing the activity or status supplied by its source."""

    values = _status_values(raw)
    if raw.get("deprecated") is True or _has_deprecated_property(raw):
        return {"stage": "retired"}
    if not isinstance(raw.get("active"), bool) and not values:
        return {}
    if stage := _stage_from_status(values):
        return {"stage": stage}
    if raw.get("active") is False:
        return {"stage": "retired"}
    return {"stage": "active"}


def _stage_from_status(values: tuple[str, ...]) -> ConceptStage | None:
    for status, stage in _STAGE_STATUS_PRIORITY:
        if status in values:
            return stage
    return None


def _has_deprecated_property(raw: Mapping[str, object]) -> bool:
    properties = raw.get("properties")
    return isinstance(properties, list) and any(
        isinstance(item, Mapping)
        and item.get("code") == "owl:deprecated"
        and item.get("value") == "true"
        for item in properties
    )


def _status_values(raw: Mapping[str, object]) -> tuple[str, ...]:
    fields = status_fields(raw)
    single = fields.get("status")
    if isinstance(single, str):
        return (single,)
    many = fields.get("statuses")
    return tuple(many) if isinstance(many, list) else ()


def shown_model(model: str) -> str:
    """The model as a caller may see it: a local directory by its name, not its path.

    A relative path of two plain parts has the form of a published name and stays as given.
    """
    published = not model.startswith((".", "~", "/")) and model.count("/") <= 1
    return model if published else PurePath(model).name or model


@dataclass(frozen=True, slots=True)
class IndexManifest:
    """Manifest fields the MCP read side relies on, not the operator payload."""

    terminology: str
    release_version: str
    release_date: str | None
    embedding_provider: str
    embedding_model: str
    concept_count: int
    built_at: str
    embedding_dimensions: int | None
    build_id: str

    def embedding_matches(self, provider: str, model: str) -> bool:
        return (self.embedding_provider, self.embedding_model) == (provider, model)

    def to_result(self) -> dict[str, Any]:
        """The manifest as the index_manifest record: its fields and its provenance."""

        return {
            "terminology": self.terminology,
            "version": self.release_version,
            "concepts": self.concept_count,
            "embedding": {
                "provider": self.embedding_provider,
                "model": shown_model(self.embedding_model),
                "dimensions": self.embedding_dimensions,
            },
            "builtAt": self.built_at,
            "provenance": self.provenance().to_dict(),
        }

    def provenance(self) -> ProvenanceEnvelope:
        """The provenance of what the index serves: the release it holds, as built."""

        return ProvenanceEnvelope(
            release=release_ref(self.terminology, self.release_version, self.release_date),
            source="evs_index",
            served_by="index",
            retrieved_at=self.built_at,
            correlation_id=call_correlation_id(),
        )


@dataclass(frozen=True, slots=True)
class SearchHit:
    concept: NcitConcept
    score: float
    rank: int
    matched_on: str
    score_components: dict[str, float] = field(default_factory=dict)

    def to_dict(self, source_uri: str | None, include_raw: bool = False) -> dict[str, Any]:
        return {
            "concept": self.concept.to_dict(source_uri, include_raw=include_raw),
            "score": self.score,
            "rank": self.rank,
            "matched_on": self.matched_on,
            "score_components": dict(self.score_components),
        }


def _with_provenance(item: Any) -> dict[str, Any]:
    """The fields of a traversal item that have a value, with its provenance as the record
    names its fields."""

    data = {f.name: getattr(item, f.name) for f in fields(item) if f.name != "provenance"}
    present = {name: value for name, value in data.items() if value is not None}
    return present | {"provenance": item.provenance.to_dict()}


@dataclass(frozen=True, slots=True)
class TraversalNode:
    code: str
    preferred_name: str | None  # None where EVS gave no name; the result then has no such field
    terminology: str
    provenance: TraversalProvenance
    source_vocabulary: str = "NCI Thesaurus"

    def to_dict(self) -> dict[str, Any]:
        return _with_provenance(self)


@dataclass(frozen=True, slots=True)
class TraversalEdge:
    source_code: str
    target_code: str
    edge_type: str
    relationship_name: str
    provenance: TraversalProvenance
    target_name: str | None = None
    source_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result = _with_provenance(self)
        if not self.relationship_name:
            result.pop("relationship_name")
        return result


@dataclass(frozen=True, slots=True)
class TraversalResult:
    start_codes: list[str]
    nodes: list[TraversalNode]
    edges: list[TraversalEdge]
    truncation: Truncation
    max_depth: int
    max_nodes: int
    max_edges: int
    # Minimal payloads already fetched by the walk, for the public concept projection.
    concepts: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Independent of the first reported bound; exhausted work must not resume.
    deadline_exhausted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_codes": list(self.start_codes),
            "nodes": [node.to_dict() for node in self.nodes],
            "edges": [edge.to_dict() for edge in self.edges],
            "truncation": self.truncation.to_dict(),
            "max_depth": self.max_depth,
            "max_nodes": self.max_nodes,
            "max_edges": self.max_edges,
        }
