"""Breadth-first NCIt traversal bounded by depth, node count and edge count.

The walk reads live EVS level by level in batched concept requests, so its cost
grows with the number of nodes expanded rather than with the number of edges.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from itertools import batched, zip_longest
from typing import Any

from .audit import emit, hashed
from .bounds import (
    Budget,
    CallDeadlineError,
    RequestBudgetError,
    check_deadline,
    current_deadline,
)
from .catalogue import polarity
from .errors import InputValidationError, call_correlation_id
from .evs import (
    EVSClient,
    EVSNotFoundError,
    EVSResponseError,
    concept_batch_target,
    concepts_by_code,
    descendants_target,
    object_list,
)
from .http_client import UpstreamTooLargeError
from .models import (
    TraversalEdge,
    TraversalNode,
    TraversalProvenance,
    TraversalResult,
    Truncation,
    attribution_of,
    release_ref,
    upstream_origin,
    utc_now_iso,
)
from .permissions import secured
from .release import ReleaseContext
from .validation import validate_concept_code

# Concepts per EVS request. Inverse relations of hub concepts run to megabytes
# each (3.4 MB for the subset concept C116977 in release 26.09d), so walks that
# follow inverse roles or inverse associations use small batches to stay under
# the response-size limit.
BATCH_SIZE = 50
INVERSE_BATCH_SIZE = 10

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EdgeKind:
    """How one edge type is read from EVS and reported."""

    list_key: str  # the relation list in an EVS concept payload
    direction: str  # "out" or "in": the way the edge is followed, as its provenance states
    include_group: str  # the include flag that makes it available
    hierarchy: bool  # a parent/child link: it has no relationship name and names its target `code`


# Edge types in the order they are followed. `descendant` uses its own endpoint, and
# the final-depth check needs only children.
EDGE_KINDS: dict[str, EdgeKind] = {
    "child": EdgeKind("children", "out", "hierarchy", True),
    "descendant": EdgeKind("children", "out", "hierarchy", True),
    "parent": EdgeKind("parents", "in", "hierarchy", True),
    "role": EdgeKind("roles", "out", "roles", False),
    "inverse_role": EdgeKind("inverseRoles", "in", "roles", False),
    "association": EdgeKind("associations", "out", "associations", False),
    "inverse_association": EdgeKind("inverseAssociations", "in", "associations", False),
}


def _available_edge_types(direction: str, included: dict[str, bool]) -> list[str]:
    return [
        edge_type
        for edge_type, kind in EDGE_KINDS.items()
        if included[kind.include_group] and direction in (kind.direction, "both")
    ]


def _default_edge_types(available: list[str]) -> list[str]:
    selected = [edge_type for edge_type in available if edge_type != "descendant"]
    if not selected:
        raise InputValidationError(
            "The include flags leave no edge type to traverse", "include_hierarchy"
        )
    return selected


def select_edge_types(
    direction: str,
    include_hierarchy: bool,
    include_roles: bool,
    include_associations: bool,
    edge_types: Iterable[str] | None,
) -> list[str]:
    """Resolve the direction, include flags and explicit edge types to follow.

    `descendant` is followed only when named in `edge_types`, because `child`
    edges already reach those concepts within the depth limit.
    """

    included = {
        "hierarchy": include_hierarchy,
        "roles": include_roles,
        "associations": include_associations,
    }
    available = _available_edge_types(direction, included)
    requested = set(edge_types or [])
    if not requested:
        return _default_edge_types(available)
    excluded = sorted(requested - set(available))
    if excluded:
        raise InputValidationError(
            f"Edge types {', '.join(excluded)} are excluded by direction "
            f"'{direction}' and the include flags",
            "edge_types",
        )
    return [edge_type for edge_type in available if edge_type in requested]


@dataclass(frozen=True, slots=True)
class _ReadOrigin:
    source_uri: str
    retrieved_at: str


@dataclass(frozen=True, slots=True)
class _ConceptRead:
    payload: dict[str, Any]
    origin: _ReadOrigin


type _Relation = tuple[str, str, dict[str, Any], _ReadOrigin]


def _fetch_batch(
    client: EVSClient, batch: list[str], release: ReleaseContext, include: str
) -> Iterator[tuple[dict[str, _ConceptRead], list[str], list[str]]]:
    """Fetch one batch, halving it while the response is too large.

    Each chunk names its concepts and their producing reads, oversized codes and requested codes.
    Oversized concepts come back with their minimal payload only. Yielding each
    successful half preserves it if a later request exhausts the budget.
    """

    try:
        yield _read_batch(client, batch, release, include), [], batch
        return
    except UpstreamTooLargeError as exc:
        emit(
            logger,
            logging.INFO,
            "traverse_batch_too_large",
            concepts=len(batch),
            errorType=type(exc).__name__,
        )
        if len(batch) == 1:
            # Relations are already lost even if the minimal fallback cannot be sent.
            yield {}, list(batch), []
            yield _read_batch(client, batch, release, "minimal"), [], batch
            return
    middle = len(batch) // 2
    yield from _fetch_batch(client, batch[:middle], release, include)
    yield from _fetch_batch(client, batch[middle:], release, include)


def _fetch_concepts(
    client: EVSClient,
    codes: list[str],
    release: ReleaseContext,
    include: str,
    batch_size: int,
) -> Iterator[tuple[dict[str, _ConceptRead], list[str], list[str]]]:
    """Fetch concepts with their relations, pinned to and verified against the release.

    Yields each successful chunk by code, missing codes and oversized codes.
    Processing each chunk before the next request preserves limit chronology.
    """

    try:
        for batch in batched(codes, batch_size, strict=False):
            for found, too_large, requested in _fetch_batch(client, list(batch), release, include):
                yield found, [code for code in requested if code not in found], too_large
    except RequestBudgetError:
        # Preserve earlier batches, including the successful half of a split batch.
        pass


# What the walk reads of a concept (node fields) and of a relation item (the target, its
# provenance). Anything else EVS sends is dropped as the batch is extracted, so a frontier
# of hub concepts does not keep megabytes of relation payload while its kinds are followed.
# A malformed relation list therefore fails here, at fetch time, not when a kind reads it.
_NODE_FIELDS = (
    "code",
    "name",
    "active",
    "conceptStatus",
    "leaf",
    "terminology",
    "version",
    "licenseText",
)
_ITEM_FIELDS = (
    "code",
    "name",
    "relatedCode",
    "relatedName",
    "type",
    "group",
    "defining",
    "qualifiers",
    "evidence",
    "licenseText",
)
_LIST_KEYS = tuple(dict.fromkeys(kind.list_key for kind in EDGE_KINDS.values()))


def _slim_item(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item[key] for key in _ITEM_FIELDS if key in item}


def _slim(raw: dict[str, Any]) -> dict[str, Any]:
    slim = {key: raw[key] for key in _NODE_FIELDS if key in raw}
    for list_key in _LIST_KEYS:
        if list_key in raw:
            slim[list_key] = [_slim_item(item) for item in object_list(raw, list_key)]
    return slim


def _read_batch(
    client: EVSClient, batch: list[str], release: ReleaseContext, include: str
) -> dict[str, _ConceptRead]:
    concepts = client.get_concepts_by_codes(batch, release=release, include=include)
    retrieved_at = utc_now_iso()
    uri = client.uri(*concept_batch_target(release.pinned_terminology, batch, include))
    origin = _ReadOrigin(source_uri=uri, retrieved_at=retrieved_at)
    return {
        code: _ConceptRead(_slim(raw), origin)
        for code, raw in concepts_by_code(concepts, batch).items()
    }


def _rotate(groups: Iterable[list[_Relation]]) -> list[_Relation]:
    return [item for row in zip_longest(*groups) for item in row if item is not None]


def _level(item: dict[str, Any], depth_limit: int) -> int:
    level = item.get("level")
    if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= depth_limit:
        raise EVSResponseError(
            f"EVS returned a descendant at level {level!r}; expected 1 to {depth_limit}"
        )
    return level


def _relationship(edge_type: str, item: dict[str, Any]) -> dict[str, str]:
    """The relationship that brought a relation item in: its kind and its name (the record
    requires one; a hierarchy link's is empty) and, for a role or an association, its code
    where upstream gave one. No code is invented."""

    name = _relationship_name(edge_type, item)
    if EDGE_KINDS[edge_type].hierarchy:
        return {"kind": edge_type, "name": name}
    relationship = {"kind": "role" if "role" in edge_type else "association", "name": name}
    code = item.get("code")
    return relationship | ({"code": str(code)} if code else {})


def _target_code(edge_type: str, item: dict[str, Any], *, terminology: str) -> str:
    # A role or association item names its target in `relatedCode`; its own
    # `code` is that of the relationship.
    target_key = "code" if EDGE_KINDS[edge_type].hierarchy else "relatedCode"
    target = item.get(target_key)
    try:
        return validate_concept_code(target, terminology)
    except InputValidationError:
        raise EVSResponseError(
            f"EVS returned a {edge_type} relation without a usable {target_key}"
        ) from None


def _relationship_name(edge_type: str, item: dict[str, Any]) -> str:
    if EDGE_KINDS[edge_type].hierarchy:
        return ""
    name = item.get("type")
    if not isinstance(name, str) or not name.strip():
        raise EVSResponseError(f"EVS returned a {edge_type} relation without a usable type")
    return name


def _name(item: Mapping[str, Any], key: str) -> str | None:
    """The concept name EVS gave, or None where it gave none."""

    name = item.get(key)
    return str(name) if name else None


def _edge(
    code: str,
    source_name: str | None,
    edge_type: str,
    item: dict[str, Any],
    provenance: TraversalProvenance,
    *,
    terminology: str,
) -> TraversalEdge:
    """Build the edge that a relation item of concept `code` stands for."""

    target = _target_code(edge_type, item, terminology=terminology)
    name_key = "name" if EDGE_KINDS[edge_type].hierarchy else "relatedName"
    return TraversalEdge(
        source_code=code,
        target_code=target,
        edge_type=edge_type,
        relationship_name=_relationship_name(edge_type, item),
        provenance=provenance,
        target_name=_name(item, name_key),
        source_name=source_name,
    )


def _missing_concepts(release: ReleaseContext, missing: list[str], depth: int) -> Exception:
    if depth == 0:
        codes = ", ".join(missing)
        return EVSNotFoundError(
            f"NCIt release {release.version} has no concept {codes}", identifiers=missing
        )
    return EVSResponseError("EVS relations refer to concepts it does not serve")


def _node_payloads(concepts: dict[str, _ConceptRead]) -> dict[str, dict[str, Any]]:
    # Retain status, not the relation lists already processed.
    return {
        code: {key: read.payload[key] for key in _NODE_FIELDS if key in read.payload}
        for code, read in concepts.items()
    }


type EdgeKey = tuple[str, str, str, str, str]
type AssertionKey = tuple[str, str, str, str, str]
type AssertionBase = tuple[str, str, str, str]

_NO_RELATION_DETAILS = json.dumps([None, None])


def _has_relation_details(edge: TraversalEdge) -> bool:
    return edge.provenance.qualifiers is not None or edge.provenance.evidence is not None


def _edge_key(edge: TraversalEdge) -> EdgeKey:
    # Names can collide, including across positive and negative relationship codes.
    identity = json.dumps(
        [(edge.provenance.relationship or {}).get("code"), edge.relationship_name]
    )
    details = json.dumps([edge.provenance.qualifiers, edge.provenance.evidence], sort_keys=True)
    return edge.source_code, edge.target_code, edge.edge_type, identity, details


def _assertion(key: EdgeKey) -> AssertionKey:
    """What the edge of this key asserts, the same from either of its two concepts.

    EVS lists an assertion at both ends, as a role here and an inverse role there. A descendant
    edge is a derived one and never stands for a child edge.
    """
    source, target, edge_type, identity, details = key
    kind = EDGE_KINDS[edge_type]
    if kind.direction == "in":
        source, target = target, source
    group = edge_type if edge_type == "descendant" else kind.include_group
    return source, target, group, identity, details


def _assertion_base(key: EdgeKey) -> AssertionBase:
    source, target, group, identity, _details = _assertion(key)
    return source, target, group, identity


def _bare_variant_is_duplicate(variants: dict[str, set[str | None]]) -> bool:
    bare_directions = variants.get(_NO_RELATION_DETAILS)
    if bare_directions is None:
        return False
    for details, directions in variants.items():
        if details == _NO_RELATION_DETAILS:
            continue
        for bare_direction in bare_directions:
            if any(direction != bare_direction for direction in directions):
                return True
    return False


def _count_dropped_assertions(
    dropped: Mapping[EdgeKey, TraversalEdge], bounds: Mapping[tuple[str, ...], str]
) -> int:
    variants_by_assertion: dict[AssertionBase, dict[str, set[str | None]]] = {}
    for key, edge in dropped.items():
        if bounds.get(key) != "edges":
            continue
        variants = variants_by_assertion.setdefault(_assertion_base(key), {})
        variants.setdefault(key[4], set()).add(edge.provenance.direction)
    return sum(
        len(variants) - _bare_variant_is_duplicate(variants)
        for variants in variants_by_assertion.values()
    )


_DETAILS = ("group", "defining", "qualifiers", "evidence")


def _details_supplied_by(edge: TraversalEdge) -> tuple[str, ...]:
    carrier = "in" if EDGE_KINDS[edge.edge_type].hierarchy else "out"
    # Group/defining are supplied at one endpoint; qualifiers/evidence belong to the relation.
    return _DETAILS if edge.provenance.direction == carrier else ("qualifiers", "evidence")


def _carries_details(edge: TraversalEdge) -> bool:
    """Whether this source row carries any details that may update its inverse edge."""

    return any(getattr(edge.provenance, name) is not None for name in _details_supplied_by(edge))


def _with_details(held: TraversalEdge, again: TraversalEdge) -> TraversalEdge:
    """The held edge, with the details of the same assertion read from its other concept.

    The edge then cites the reply that supplied them; how the walk first reached it stays.
    """
    old, new = held.provenance, again.provenance
    if old.direction == new.direction or not _carries_details(again):
        return held
    carried = set(_details_supplied_by(again))
    kept = {
        name: getattr(old, name)
        for name in (*_DETAILS, "attribution")
        if name not in carried or getattr(new, name) is None
    }
    return replace(
        held,
        provenance=replace(
            new, depth=old.depth, direction=old.direction, relationship=old.relationship, **kept
        ),
    )


@dataclass
class _Walk:
    """One traversal in progress: its limits and what it has emitted so far."""

    client: EVSClient
    release: ReleaseContext
    edge_types: list[str]
    budget: Budget
    name_filter: set[str]
    starts: set[str]
    exclusions: frozenset[str]
    include_negative: bool = True
    expandable: set[str] = field(default_factory=set)
    correlation_id: str = field(default_factory=call_correlation_id)
    nodes: dict[str, TraversalNode] = field(default_factory=dict)
    concepts: dict[str, dict[str, Any]] = field(default_factory=dict)
    deadline_exhausted: bool = False
    depth_omitted: dict[str, set[str]] = field(default_factory=dict)
    edges: list[TraversalEdge] = field(default_factory=list)
    # Each assertion's qualifier/evidence variant and the position of its edge.
    seen_assertions: dict[AssertionBase, dict[str, int]] = field(default_factory=dict)
    unexpanded: list[str] = field(default_factory=list)
    dropped_by_kind: dict[str, dict[EdgeKey, TraversalEdge]] = field(default_factory=dict)
    # Insertion order is the chronology of unresolved omissions. Edge keys identify dropped
    # assertions; one-part keys identify a kind whose lists went unread.
    bounds_reached: dict[tuple[str, ...], str] = field(default_factory=dict)
    # Descendants of the start codes by level; level n is emitted with the
    # other edges that reach depth n.
    descendants: dict[int, list[_Relation]] = field(default_factory=dict)
    # Edge types whose relations come with the concept payload; descendants
    # have their own request.
    payload_types: list[str] = field(init=False)
    batch_size: int = field(init=False)

    def __post_init__(self) -> None:
        self.expandable.update(self.starts)
        self.payload_types = [
            edge_type for edge_type in self.edge_types if edge_type != "descendant"
        ]
        inverse = any(edge_type.startswith("inverse") for edge_type in self.edge_types)
        self.batch_size = INVERSE_BATCH_SIZE if inverse else BATCH_SIZE

    def _provenance(
        self,
        depth: int,
        origin: _ReadOrigin,
        edge_type: str | None = None,
        item: dict[str, Any] | None = None,
        upstream: dict[str, Any] | None = None,
    ) -> TraversalProvenance:
        """The provenance of an item at `depth` from its producing read; `edge_type` and `item` name
        the relation that brought it in, and the concept asked about has none."""

        item = item or {}
        relationship = _relationship(edge_type, item) if edge_type else None
        return TraversalProvenance(
            release=release_ref(self.release.terminology, self.release.version, self.release.date),
            source="evs_rest",
            served_by="live",
            retrieved_at=origin.retrieved_at,
            correlation_id=self.correlation_id,
            source_uri=origin.source_uri,
            upstream=upstream,
            attribution=attribution_of(item, "evs"),
            depth=depth,
            relationship=relationship,
            direction=EDGE_KINDS[edge_type].direction if edge_type else None,
            polarity=polarity(relationship.get("code"), self.exclusions) if relationship else None,
            group=item.get("group"),
            defining=item.get("defining"),
            qualifiers=item.get("qualifiers"),
            evidence=item.get("evidence"),
        )

    def _node(self, code: str, name: str | None, provenance: TraversalProvenance) -> TraversalNode:
        return TraversalNode(
            code=code,
            preferred_name=name,
            terminology=self.release.terminology,
            provenance=provenance,
        )

    def _mark_unexpanded(self, codes: Iterable[str], kinds: Iterable[str]) -> None:
        self.unexpanded += [code for code in codes if code not in self.unexpanded]
        self._mark_unread(kinds, "upstream_cap")

    def _mark_unread(self, kinds: Iterable[str], bound: str) -> None:
        for kind in kinds:
            self.bounds_reached.setdefault((kind,), bound)

    def _mark_unread_starts(
        self, frontier: list[str], concepts: dict[str, _ConceptRead], depth: int
    ) -> None:
        # A start code the budget left unread is missing from the nodes whichever edge types
        # were selected, so every kind reports it. Only a depth claim, which was made without
        # the unread starts, gives way; an earlier real bound remains the one reported.
        if depth != 0 or set(frontier) <= concepts.keys():
            return
        for kind in self.edge_types:
            if self.bounds_reached.get((kind,), "depth") == "depth":
                self.bounds_reached[(kind,)] = "requests"

    def truncation(self) -> Truncation:
        """The record of the first bound that dropped anything, counting what it dropped.

        The concepts and relations beyond a dropped one were never read, so the count is a
        lower bound, and `exact` is False.
        """

        record = self._bound_record()
        if record.occurred and len(self.edge_types) > 1:
            return replace(
                record, per_kind={kind: self._bound_record(kind) for kind in self.edge_types}
            )
        return record

    def _bound_record(self, kind: str | None = None) -> Truncation:
        first = next(
            (key for key in self.bounds_reached if self._reportable(key, kind)),
            None,
        )
        if first is None:
            return Truncation(occurred=False)
        bound = self.bounds_reached[first]
        first_kind = self._bound_kind(first)
        limit, reached, omitted = self._figures(bound, kind, first_kind)
        return Truncation(
            occurred=True,
            bound=bound,
            limit=limit,
            reached=reached,
            omitted=omitted,
            exact=False,
        )

    def _figures(self, bound: str, kind: str | None, first_kind: str) -> tuple[int, int, int]:
        """The limit, the amount reached and the count dropped, computed for `bound` only."""

        if bound == "deadline" and (deadline := current_deadline()):
            return deadline.figures()
        figures: dict[str, Callable[[], tuple[int, int, int]]] = {
            "depth": lambda: (self.budget.depth, self.budget.depth, self._depth_count(kind)),
            "nodes": lambda: (
                self.budget.nodes,
                len(self.nodes),
                self._kind_omitted(kind, "nodes"),
            ),
            "edges": lambda: (
                self.budget.edges,
                len(self.edges),
                self._kind_omitted(kind, "edges"),
            ),
            # The bound is recorded only while per_kind is set (bounds.py), so 0 never shows.
            "kind_budget": lambda: (
                self.budget.per_kind or 0,
                self.budget.added_by_kind[first_kind],
                self._kind_omitted(first_kind, "kind_budget"),
            ),
            "requests": lambda: (self.budget.requests, self.budget.attempts, int(kind is None)),
            "upstream_cap": lambda: (
                self.client.max_response_bytes,
                self.client.max_response_bytes,
                len(self.unexpanded) if kind is None else 0,
            ),
        }
        return figures[bound]()

    def _reportable(self, key: tuple[str, ...], kind: str | None) -> bool:
        return (kind is None or self._bound_kind(key) == kind) and (
            not self.budget.paged or self.bounds_reached[key] != "nodes"
        )

    def _depth_count(self, kind: str | None) -> int:
        if kind is not None:
            return len(self.depth_omitted.get(kind, set()))
        return len(set().union(*self.depth_omitted.values()))

    @staticmethod
    def _bound_kind(key: tuple[str, ...]) -> str:
        return key[0] if len(key) == 1 else key[2]

    def _dropped(self, kind: str | None) -> dict[EdgeKey, TraversalEdge]:
        """The dropped edges of one kind, or of all."""

        if kind is not None:
            return self.dropped_by_kind.get(kind, {})
        return {key: edge for group in self.dropped_by_kind.values() for key, edge in group.items()}

    def _kind_omitted(self, kind: str | None, bound: str) -> int:
        dropped = self._dropped(kind)
        if bound == "edges":
            return _count_dropped_assertions(dropped, self.bounds_reached)
        return len({edge.target_code for edge in dropped.values()} - self.nodes.keys())

    def _depth_types(self, frontier: list[str]) -> list[str]:
        # A depth check cannot improve a bound already reported. An exactly full
        # result with no dropped node still needs the check to distinguish a leaf.
        if "nodes" in self.bounds_reached.values():
            return []
        truncated = {self._bound_kind(key) for key in self.bounds_reached}
        kinds = [kind for kind in self.edge_types if kind not in truncated]
        self._mark_inverse_depth(frontier, kinds)
        return [kind for kind in kinds if not kind.startswith("inverse")]

    def _mark_inverse_depth(self, frontier: list[str], kinds: list[str]) -> None:
        # Hub inverse lists can be megabytes each. Do not fetch them solely to
        # count continuation: zero is an explicit lower bound, not a leaf claim.
        for kind in kinds:
            if kind.startswith("inverse") and frontier:
                self.bounds_reached.setdefault((kind,), "depth")

    @staticmethod
    def _needs_fetch(frontier: list[str], depth: int, kinds: list[str]) -> bool:
        # Always verify the starts, including a depth-zero walk.
        return depth == 0 or bool(kinds and frontier)

    def fetch(self, frontier: list[str], depth: int) -> dict[str, _ConceptRead]:
        """Read the concepts of the frontier, with the relations to follow from them."""

        kinds = self._depth_types(frontier) if depth == self.budget.depth else self.payload_types
        if not self._needs_fetch(frontier, depth, kinds):
            return {}
        relations = list(dict.fromkeys(EDGE_KINDS[edge_type].list_key for edge_type in kinds))
        include = ",".join(["minimal", *relations])
        concepts: dict[str, _ConceptRead] = {}
        try:
            for found, missing, oversized in _fetch_concepts(
                self.client, frontier, self.release, include, self.batch_size
            ):
                # Kept first: the depth check below may run out of time, not the verified batch.
                concepts.update(found)
                self._checked_chunk(found, missing, oversized, depth, kinds)
        except CallDeadlineError:
            # Retain verified initial batches before deciding whether a partial graph exists.
            self.concepts.update(_node_payloads(concepts))
            self.start(frontier, concepts, depth)
            raise
        if self.budget.exhausted:
            self._mark_unread(kinds, "requests")
        self._mark_unread_starts(frontier, concepts, depth)
        self.concepts.update(_node_payloads(concepts))
        return concepts

    def _checked_chunk(
        self,
        found: dict[str, _ConceptRead],
        missing: list[str],
        oversized: list[str],
        depth: int,
        kinds: list[str],
    ) -> None:
        if missing:
            raise _missing_concepts(self.release, missing, depth)
        if oversized:
            # Their relation lists are absent, so no depth claim is made from them.
            emit(
                logger,
                logging.WARNING,
                "traverse_relations_too_large",
                # A secured caller's arguments, and codes read from them, are logged as hashes.
                codes=[hashed(code) for code in oversized] if secured() else oversized,
                bound="NCI_SIP_EVS_MAX_RESPONSE_BYTES",
            )
            self._mark_unexpanded(oversized, kinds)
        if depth == self.budget.depth:
            self._check_depth(found, kinds)

    def _check_depth(self, concepts: dict[str, _ConceptRead], kinds: list[str]) -> None:
        """Note each kind that has an unseen target one level beyond the last frontier."""

        for _source, kind, item, _origin in self._payload_relations(
            list(concepts), concepts, kinds
        ):
            check_deadline()
            target = _target_code(kind, item, terminology=self.release.terminology)
            if target in self.nodes or target in self.starts:
                continue
            # These relations are only counted, so a missing name matters only to the name filter.
            if self.name_filter and self._name_excluded(_relationship_name(kind, item)):
                continue
            self.depth_omitted.setdefault(kind, set()).add(target)
            self.bounds_reached.setdefault((kind,), "depth")

    def start(
        self, start_codes: list[str], concepts: dict[str, _ConceptRead], depth: int = 0
    ) -> None:
        """Emit the start nodes and read their descendants when those are followed."""

        if depth != 0:
            return
        for code in start_codes:
            if code not in concepts:
                continue
            read = concepts[code]
            raw = read.payload
            # A start code was read in full, so EVS said where it comes from; a node reached
            # through a relation list was named there and nothing more.
            provenance = self._provenance(0, read.origin, upstream=upstream_origin(raw))
            self.nodes[code] = self._node(code, _name(raw, "name"), provenance)
        if self.budget.depth > 0 and "descendant" in self.edge_types:
            self._read_descendants(list(self.nodes))

    def _mark_deadline(self) -> None:
        self._mark_unread(self.edge_types, "deadline")

    def _read_descendants(self, start_codes: list[str]) -> None:
        for code in start_codes:
            try:
                items = self.client.get_descendants(code, self.budget.depth, release=self.release)
            except UpstreamTooLargeError as exc:
                emit(
                    logger,
                    logging.WARNING,
                    "traverse_descendants_too_large",
                    code=code,
                    errorType=type(exc).__name__,
                )
                self._mark_unexpanded([code], ["descendant"])
                continue
            except RequestBudgetError:
                self._mark_unread(["descendant"], "requests")
                break
            retrieved_at = utc_now_iso()
            uri = self.client.uri(
                *descendants_target(self.release.pinned_terminology, code, self.budget.depth)
            )
            origin = _ReadOrigin(source_uri=uri, retrieved_at=retrieved_at)
            for item in items:
                check_deadline()
                level = _level(item, self.budget.depth)
                self.descendants.setdefault(level, []).append((code, "descendant", item, origin))

    def _found(
        self, frontier: list[str], concepts: dict[str, _ConceptRead], depth: int
    ) -> list[_Relation]:
        """The relation items that lead from the frontier to depth + 1."""

        found = self._payload_relations(frontier, concepts, self.payload_types)
        found.extend(self.descendants.get(depth + 1, ()))
        grouped: dict[str, list[_Relation]] = {kind: [] for kind in self.edge_types}
        for item in found:
            check_deadline()
            grouped[item[1]].append(item)
        return _rotate(grouped.values())

    @staticmethod
    def _payload_relations(
        frontier: list[str], concepts: dict[str, _ConceptRead], kinds: list[str]
    ) -> list[_Relation]:
        return [
            (code, edge_type, item, read.origin)
            for code in frontier
            if (read := concepts.get(code)) is not None
            for edge_type in kinds
            for item in object_list(read.payload, EDGE_KINDS[edge_type].list_key)
        ]

    def _matching_position(self, edge: TraversalEdge, key: EdgeKey) -> tuple[bool, int | None]:
        """Match an assertion exactly, or use missing details at the inverse endpoint."""

        variants = self.seen_assertions.get(_assertion_base(key))
        if variants is None:
            return False, None
        if (position := variants.get(key[4])) is not None:
            return True, position
        if not _has_relation_details(edge):
            opposite = self._opposite_positions(edge, variants)
            return bool(opposite), opposite[0] if len(opposite) == 1 else None
        bare = variants.get(_NO_RELATION_DETAILS)
        if bare is not None and self.edges[bare].provenance.direction != edge.provenance.direction:
            return True, bare
        return False, None

    def _opposite_positions(self, edge: TraversalEdge, variants: dict[str, int]) -> list[int]:
        return [
            position
            for position in variants.values()
            if self.edges[position].provenance.direction != edge.provenance.direction
        ]

    def _skips(self, edge: TraversalEdge, key: EdgeKey) -> bool:
        """Whether the name filter excludes the edge or its assertion was emitted before."""

        matched, position = self._matching_position(edge, key)
        if not matched:
            return self._name_excluded(edge.relationship_name)
        if position is not None:
            held = self.edges[position]
            if key[4] != _NO_RELATION_DETAILS and not _has_relation_details(held):
                variants = self.seen_assertions[_assertion_base(key)]
                variants.pop(_NO_RELATION_DETAILS)
                variants[key[4]] = position
            self.edges[position] = _with_details(held, edge)
        return True

    def _name_excluded(self, relationship_name: str) -> bool:
        """Whether the relationship-name filter excludes this name; hierarchy has none."""

        return bool(
            self.name_filter
            and relationship_name
            and relationship_name.lower() not in self.name_filter
        )

    def _add(self, edge: TraversalEdge) -> bool:
        """Emit an allowed edge; return whether its target newly qualifies for expansion."""

        key = _edge_key(edge)
        if self._skips(edge, key):
            return False
        new_node = edge.target_code not in self.nodes
        if self._drops(edge, key, new_node):
            return False
        self.seen_assertions.setdefault(_assertion_base(key), {})[key[4]] = len(self.edges)
        self.edges.append(edge)
        if new_node:
            self.budget.added_by_kind[edge.edge_type] += 1
            held = replace(edge.provenance, attribution=None)
            self.nodes[edge.target_code] = self._node(edge.target_code, edge.target_name, held)
        eligible = self.include_negative or edge.provenance.polarity != "negative"
        if eligible and edge.target_code not in self.expandable:
            self.expandable.add(edge.target_code)
            return True
        return False

    def _bound_for(self, edge: TraversalEdge, new: bool) -> str | None:
        bound = self.budget.node_bound(len(self.nodes), edge.edge_type) if new else None
        if bound is None and len(self.edges) >= self.budget.edges:
            return "edges"
        return bound

    def _adds_no_page_node(self, edge: TraversalEdge, new: bool) -> bool:
        """Whether a page, which shows nodes only, has no use for the edge and must not keep it."""

        if new and len(self.nodes) >= self.budget.nodes:
            # One mark for all of them, in the edge form: a kind's own key records unread lists.
            self.bounds_reached.setdefault(("", "", edge.edge_type, "", ""), "nodes")
            return True
        return not new

    def _drops(self, edge: TraversalEdge, key: EdgeKey, new: bool) -> bool:
        if self.budget.paged:
            return self._adds_no_page_node(edge, new)
        bound = self._bound_for(edge, new)
        if bound is None:
            return False
        self.dropped_by_kind.setdefault(edge.edge_type, {}).setdefault(key, edge)
        if not new and self.bounds_reached.get(key) in {"nodes", "kind_budget"}:
            del self.bounds_reached[key]
        self.bounds_reached.setdefault(key, bound)
        return True

    def _reconcile_edges(self) -> list[str]:
        """Another kind may have admitted a target whose earlier edge hit its kind budget."""

        reached = []
        for dropped in self.dropped_by_kind.values():
            for key, edge in list(dropped.items()):
                check_deadline()
                if self._add(edge):
                    reached.append(edge.target_code)
                if self._matching_position(edge, key)[0]:
                    del dropped[key]
                    self.bounds_reached.pop(key)
        return reached

    def stopped(self, frontier: list[str], depth: int) -> bool:
        if self.budget.exhausted:
            bound = "requests"
        elif "edges" in self.bounds_reached.values():
            bound = "edges"
        else:
            return False
        self._mark_unread(self._remaining_kinds(frontier, depth), bound)
        return True

    def _remaining_kinds(self, frontier: list[str], depth: int) -> list[str]:
        kinds = list(self.payload_types) if frontier else []
        final_descendants = (
            frontier and depth + 1 == self.budget.depth and "descendant" in self.edge_types
        )
        if final_descendants or any(level > depth + 1 for level in self.descendants):
            kinds.append("descendant")
        return kinds

    def follow(
        self, frontier: list[str], concepts: dict[str, _ConceptRead], depth: int
    ) -> list[str]:
        """Emit frontier edges and return newly eligible expansion targets."""

        reached: list[str] = []
        for code, edge_type, item, origin in self._found(frontier, concepts, depth):
            check_deadline()
            provenance = self._provenance(depth + 1, origin, edge_type, item)
            edge = _edge(
                code,
                self.nodes[code].preferred_name,
                edge_type,
                item,
                provenance,
                terminology=self.release.terminology,
            )
            if self._add(edge):
                reached.append(edge.target_code)
        reached.extend(self._reconcile_edges())
        return reached

    def result(self, start_codes: list[str]) -> TraversalResult:
        return TraversalResult(
            start_codes=start_codes,
            nodes=list(self.nodes.values()),
            edges=self.edges,
            truncation=self.truncation(),
            max_depth=self.budget.depth,
            max_nodes=self.budget.nodes,
            max_edges=self.budget.edges,
            concepts=self.concepts,
            deadline_exhausted=self.deadline_exhausted,
        )


def traverse_ncit(
    client: EVSClient,
    start_codes: list[str],
    release: ReleaseContext,
    edge_types: list[str],
    budget: Budget,
    *,
    exclusions: frozenset[str],
    relationship_names: list[str] | None = None,
    include_negative: bool = True,
) -> TraversalResult:
    """Walk breadth-first from the start codes along the given edge types.

    `start_codes` is the output of `validate_traversal`, which makes them
    distinct and fit the node limit, and `edge_types` is the output of
    `select_edge_types`. The caller builds one `budget` and scopes it around
    release discovery and this walk so the HTTP client counts the same attempts.
    Every request is pinned to `release`, and each fetched concept is verified against it.

    The walk proceeds one depth at a time over all start codes together, so
    nearer nodes claim the node and edge limits before farther ones. A
    `descendant` edge runs from a start code to a descendant that EVS places
    within `budget.depth` hierarchy levels, and reaches as deep as that level.
    EVS gives a descendant one level, which can exceed its shortest path.

    An edge is emitted only when both of its nodes are. The truncation record
    names the first node, edge, kind or response-size bound that dropped something.
    Request exhaustion preserves the graph and reports requests unless an earlier
    bound dropped something; it raises RequestBudgetError when no start was read.
    The last frontier is read with the selected relation lists to detect depth cuts.
    Forward kinds count distinct unseen targets as omitted; leaves and cycles do not.
    Descendant checks use only the last frontier's children. Inverse kinds never fetch
    final lists solely to check continuation: any nonempty final frontier reports
    depth for selected inverse kinds with omitted=0 and exact=false. Continuation is unknown.
    A prior global node cut skips the check; kinds already truncated are excluded.
    """

    walk = _Walk(
        client=client,
        release=release,
        edge_types=edge_types,
        budget=budget,
        name_filter={name.lower() for name in relationship_names or []},
        starts=set(start_codes),
        exclusions=exclusions,
        include_negative=include_negative,
    )
    try:
        return _run_walk(walk, start_codes)
    except CallDeadlineError:
        walk.deadline_exhausted = True
        if not walk.nodes:
            raise
        walk._mark_deadline()
        return walk.result(start_codes)


def _run_walk(walk: _Walk, start_codes: list[str]) -> TraversalResult:
    frontier = start_codes
    concepts = walk.fetch(frontier, 0)
    walk.start(start_codes, concepts)
    if not walk.nodes and walk.budget.exhausted:
        raise RequestBudgetError(walk.budget.requests, walk.budget.attempts)
    for depth in range(walk.budget.depth):
        check_deadline()
        frontier = walk.follow(frontier, concepts, depth)
        if walk.stopped(frontier, depth):
            break
        concepts = walk.fetch(frontier, depth + 1)
    return walk.result(start_codes)
