"""Read operations used by tools, resources and readiness."""

from typing import Protocol

from .models import IndexManifest, NcitConcept, SearchHit


class IndexPort[Provider](Protocol):
    """Snapshot reads, never operator writes or evaluation."""

    def get_active_manifest(self) -> IndexManifest | None:
        """Return the active manifest, or None when no completed build is active."""
        ...

    def verify_active(
        self, provider: Provider, *, require_search_modes: bool = False
    ) -> IndexManifest:
        """Verify the active index, including semantic and hybrid when required."""
        ...

    def get_concept_snapshot(self, code: str) -> tuple[IndexManifest | None, NcitConcept | None]:
        """Read one snapshot; absent build means (None, None), absent code means no concept."""
        ...

    def search_page(
        self,
        query: str,
        embedding_provider: Provider,
        limit: int = 10,
        mode: str = "hybrid",
        *,
        requested_release: str | None = None,
        offset: int = 0,
        build_id: str | None = None,
        retired_status: str | None = None,
    ) -> tuple[list[SearchHit], int, IndexManifest]:
        """Read page/count/manifest atomically; reject a changed build or mismatched release."""
        ...
