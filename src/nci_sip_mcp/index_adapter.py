"""The read-side index port and its single local adapter."""

import logging
from typing import Any

from ncit_index.embeddings import EmbeddingProvider
from ncit_index.errors import IndexCompatibilityError, IndexReleaseError
from ncit_index.index import LocalIndex
from ncit_index.records import Concept as StoredConcept
from ncit_index.records import IndexManifest as StoredManifest

from .audit import emit
from .errors import PlatformError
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


class NcitIndexIdentityError(IndexCompatibilityError):
    """The snapshot or its payload cannot be served as the selected NCIt release."""


def _ncit_manifest(manifest: StoredManifest) -> IndexManifest:
    if manifest.terminology != "ncit":
        raise NcitIndexIdentityError("The active index does not contain NCIt")
    return manifest_record(manifest)


def _ncit_concept(concept: StoredConcept, manifest: IndexManifest | None) -> NcitConcept:
    if manifest is None or (concept.terminology, concept.release_version) != (
        manifest.terminology,
        manifest.release_version,
    ):
        raise NcitIndexIdentityError("The stored concept does not match the NCIt index identity")
    if any(
        key in concept.raw and concept.raw[key] != value
        for key, value in (
            ("terminology", manifest.terminology),
            ("version", manifest.release_version),
        )
    ):
        raise NcitIndexIdentityError(
            "The stored EVS payload does not match the NCIt index identity"
        )
    return NcitConcept(**concept.to_stored())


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
            hits, total, manifest = self.local.search_page(
                query,
                embedding_provider,
                limit,
                mode,
                requested_release=requested_release,
                offset=offset,
                build_id=build_id,
                retired_status=retired_status,
            )
        except IndexReleaseError as error:
            raise index_release_error(
                error.details["requested"], error.details["served"][0]
            ) from None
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
