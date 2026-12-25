"""The read-side index port and its single local adapter."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from threading import TIMEOUT_MAX, Lock
from typing import Any

from terminology_semantic_index.embeddings import EmbeddingProvider
from terminology_semantic_index.index import LocalIndex, PageQuery, SearchPin
from terminology_semantic_index.records import Concept as StoredConcept
from terminology_semantic_index.records import IndexManifest as StoredManifest

from .audit import emit
from .bounds import Deadline, check_deadline, current_deadline
from .errors import PlatformError
from .index_errors import IndexIdentityError, IndexReleaseError
from .models import IndexManifest, NcitConcept, SearchHit, Truncation
from .validation import MAX_INDEX_SEARCH_LIMIT, release_value, validate_search

# Events an operator must act on, not just read.
_WARNING_EVENTS = frozenset(
    {
        "index_build_removal_pending",
        "index_model_revision_mismatch",
        "index_model_revision_unknown",
    }
)


def index_event(name: str, details: dict[str, Any]) -> None:
    """Preserve the existing audit logger and event fields for local operations."""
    level = logging.WARNING if name in _WARNING_EVENTS else logging.INFO
    emit(logging.getLogger("nci_sip_mcp.index"), level, name, **details)


def manifest_record(manifest: StoredManifest) -> IndexManifest:
    return IndexManifest(
        terminology=manifest.terminology,
        release_version=manifest.release_version,
        release_date=manifest.release_date,
        embedding_provider=manifest.embedding_provider,
        embedding_model=manifest.embedding_model,
        concept_count=manifest.concept_count,
        built_at=manifest.built_at,
        embedding_dimensions=manifest.embedding_dimensions,
        build_id=manifest.build_id,
    )


def _ncit_manifest(manifest: StoredManifest) -> IndexManifest:
    if manifest.terminology != "ncit":
        raise IndexIdentityError("The active index does not contain NCIt")
    return manifest_record(manifest)


def _ncit_concept(concept: StoredConcept, manifest: IndexManifest | None) -> NcitConcept:
    if manifest is None or (concept.terminology, concept.release_version) != (
        manifest.terminology,
        manifest.release_version,
    ):
        raise IndexIdentityError("The stored concept does not match the NCIt index identity")
    if any(
        key in concept.raw and concept.raw[key] != value
        for key, value in (
            ("terminology", manifest.terminology),
            ("version", manifest.release_version),
        )
    ):
        raise IndexIdentityError("The stored EVS payload does not match the NCIt index identity")
    return NcitConcept(
        code=concept.code,
        preferred_name=concept.preferred_name,
        source_vocabulary=concept.source_vocabulary,
        terminology=concept.terminology,
        release_version=concept.release_version,
        release_date=concept.release_date,
        retrieved_at=concept.retrieved_at,
        source=concept.source,
        evidence=deepcopy(concept.evidence),
        raw=deepcopy(concept.raw),
    )


def index_release_error(
    requested: str, served: object, *, current_channel: str | None = None
) -> PlatformError:
    """Apply the MCP detail contract without adding MCP dependencies to the index package."""
    version = release_value(served)
    if version is None:
        return PlatformError(
            "release_mismatch",
            "Stored release data is unavailable. Use resolve_release for the current EVS "
            "release, not the stored content's release. Rebuild and activate the index.",
            requested=requested,
            source="index",
            withheld=["served"],
        )
    message = "The index holds another release. Rebuild it for the requested release."
    if current_channel is not None:
        message = (
            f"The index does not hold the current {current_channel} release. Build it with "
            "index-build and activate its passing build with index-activate, or use "
            "live_only to read live EVS without consulting the index."
        )
    return PlatformError(
        "release_mismatch",
        message,
        requested=requested,
        served=[version],
        source="index",
    )


def results_truncation(scored: int, limit: int) -> Truncation:
    if scored <= limit:
        return Truncation(occurred=False)
    return Truncation(
        occurred=True,
        bound="results",
        limit=limit,
        reached=limit,
        omitted=scored - limit,
        exact=True,
    )


# One for the process: every adapter's searches compete for the same interpreter.
_search_turn = Lock()


def _wait(deadline: Deadline) -> float:
    """The time left, within what a lock accepts; the setting allows more."""
    return min(max(deadline.remaining(), 0), TIMEOUT_MAX)


@contextmanager
def _one_search_at_a_time() -> Iterator[None]:
    """Wait for a turn, and work in it, only within the call's elapsed-time budget."""
    check_deadline()
    deadline = current_deadline()
    # Work outside a call has no deadline: -1 waits without a limit.
    while not _search_turn.acquire(timeout=_wait(deadline) if deadline else -1):
        check_deadline()
    try:
        # The turn can come in time and the thread still go on after the deadline.
        check_deadline()
        yield
    finally:
        _search_turn.release()
    check_deadline()


class LocalIndexAdapter:
    def __init__(self, index: LocalIndex) -> None:
        self.local = index

    def get_active_manifest(self) -> IndexManifest | None:
        manifest = self.local.get_active_manifest()
        return _ncit_manifest(manifest) if manifest else None

    def verify_active(self, provider: EmbeddingProvider) -> IndexManifest:
        return _ncit_manifest(self.local.verify_active(provider))

    def get_concept_snapshot(self, code: str) -> tuple[IndexManifest | None, NcitConcept | None]:
        manifest, concept = self.local.get_concept_snapshot(code)
        selected = _ncit_manifest(manifest) if manifest else None
        return selected, _ncit_concept(concept, selected) if concept else None

    def search_page(
        self,
        query: str,
        embedding_provider: EmbeddingProvider,
        limit: int = 10,
        mode: str = "hybrid",
        *,
        requested_release: str | None = None,
        offset: int = 0,
        build_id: str | None = None,
        retired_status: str | None = None,
    ) -> tuple[list[SearchHit], int, IndexManifest]:
        query, limit, mode = validate_search(query, limit, mode, maximum=MAX_INDEX_SEARCH_LIMIT)
        try:
            with _one_search_at_a_time():
                hits, total, manifest = self.local.search_page(
                    PageQuery(query, limit, mode, offset, retired_status),
                    embedding_provider,
                    pin=SearchPin(source="ncit", release=requested_release, build_id=build_id),
                )
        except IndexReleaseError as error:
            match error.details:
                case {"requested": str(requested), "served": [served]}:
                    raise index_release_error(requested, served) from None
                case _:
                    raise
        selected = _ncit_manifest(manifest)
        return (
            [
                SearchHit(
                    _ncit_concept(hit.concept, selected),
                    hit.score,
                    hit.rank,
                    hit.matched_on,
                    hit.score_components,
                )
                for hit in hits
            ],
            total,
            selected,
        )


def open_read_index(data_dir: Path) -> LocalIndexAdapter:
    """Open the local index for serving; operators open theirs with `indexing.open_index`."""
    return LocalIndexAdapter(LocalIndex(data_dir, on_event=index_event))
