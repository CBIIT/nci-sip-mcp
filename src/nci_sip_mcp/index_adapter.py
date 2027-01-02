"""The read-side index port and its single local adapter."""

import logging
from collections.abc import Generator, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import TIMEOUT_MAX, Lock

from terminology_semantic_index.catalog import Manifest
from terminology_semantic_index.embeddings import EmbeddingProvider
from terminology_semantic_index.engine import SemanticIndex
from terminology_semantic_index.fusion import Mode, Ranking
from terminology_semantic_index.results import Hit, Record
from terminology_semantic_index.sqlite_store import SqliteStore
from terminology_semantic_index.store import Filter

from .audit import emit
from .bounds import Deadline, check_deadline, current_deadline
from .errors import InputValidationError, PlatformError
from .evs import normalize_concept
from .index_errors import (
    IndexCompatibilityError,
    IndexIdentityError,
    IndexQueryError,
    IndexSearchModesError,
    IndexStateError,
    IndexStorageError,
    NoActiveIndexError,
)
from .models import IndexManifest, NcitConcept, SearchHit, Truncation
from .validation import MAX_INDEX_SEARCH_LIMIT, release_value, validate_search

# A name of its own: the engine before 1.0.0 kept schema 6 in `nci_si.sqlite3`, which this one
# cannot read. That file stays as it is, so an earlier server version can still serve it.
STORE_NAME = "terminology_index.sqlite3"
_EARLIER_STORE_NAME = "nci_si.sqlite3"
# The weights callers have always had, named because the package's defaults differ. An evaluation
# counts only for the weights it was measured with: changing them needs new floors.
RANKING = Ranking(lexical_weight=0.55, vector_weight=0.45)
STATUS_ATTRIBUTE = "status"

_logger = logging.getLogger("nci_sip_mcp.index")
_MODES: dict[str, Mode] = {"bm25": "lexical", "vector": "vector", "hybrid": "hybrid"}
# Events an operator must act on, not just read.
_WARNING_EVENTS = frozenset(
    {
        "index_build_removal_pending",
        "index_build_unfinished",
        "index_evaluation_regressed",
        "index_model_revision_unknown",
        "index_store_at_risk",
    }
)
# Diagnostics carry no exception text: it can name paths.
_PRIVATE_DETAILS = frozenset({"reason", "reasons"})


def index_event(name: str, details: dict[str, object]) -> None:
    """Log an event of the package under the field names this server's audit records have."""
    fields = {key: value for key, value in details.items() if key not in _PRIVATE_DETAILS}
    if "records" in fields:
        fields["concepts"] = fields.pop("records")
    match fields.pop("releases", None):
        case {"ncit": str(version)}:
            fields["release"] = version
        case _:
            pass
    level = logging.WARNING if name in _WARNING_EVENTS else logging.INFO
    emit(_logger, level, name, **fields)


def open_semantic_index(data_dir: Path, provider: EmbeddingProvider | None = None) -> SemanticIndex:
    """Open the store with this server's ranking, for the read port and for operators alike."""
    return SemanticIndex(
        SqliteStore(data_dir / STORE_NAME), provider, ranking=RANKING, on_event=index_event
    )


@contextmanager
def missing_store_is_inactive() -> Generator[None]:
    """Before the first build there is no store, which is the absence of an index, not damage."""
    try:
        yield
    except IndexStorageError as error:
        if error.code != "no_collection":
            raise
        raise NoActiveIndexError("No active NCIt index is available") from None


def manifest_record(manifest: Manifest) -> IndexManifest:
    """The manifest of a completed NCIt build, or a refusal of any other source."""
    if [release.source for release in manifest.releases] != ["ncit"]:
        raise IndexIdentityError("The index build does not contain NCIt")
    if manifest.embedding is None or manifest.counts is None:
        raise IndexStateError(f"Build {manifest.build_id} is not complete")
    (release,) = manifest.releases
    return IndexManifest(
        terminology=release.source,
        release_version=release.version,
        release_date=release.date,
        embedding_provider=manifest.embedding.provider,
        embedding_model=manifest.embedding.model,
        concept_count=manifest.counts.records,
        built_at=manifest.started_at,
        embedding_dimensions=manifest.embedding.dimensions,
        build_id=manifest.build_id,
    )


def _ncit_concept(record: Record, manifest: IndexManifest) -> NcitConcept:
    match record.payload:
        case {"raw": dict(raw)}:
            retrieved_at = _usable_retrieval_time(record.payload.get("retrievedAt"))
        case _:
            raise IndexIdentityError("The stored concept was not written by this server")
    if (raw.get("code"), raw.get("terminology"), raw.get("version")) != (
        record.key,
        manifest.terminology,
        manifest.release_version,
    ):
        raise IndexIdentityError("The stored EVS payload does not match the NCIt index identity")
    concept = normalize_concept(
        raw,
        manifest.release_date,
        "active_cache",
        retrieved_at,
        use_current_time=retrieved_at is not None,
    )
    match record.payload.get("origin"):
        case {"archive": str(archive), "member": str(member), "sha256": str(digest)}:
            return replace(concept, origin={"archive": archive, "member": member, "sha256": digest})
        case None:
            return concept
        case _:
            raise IndexIdentityError("The stored concept names no usable archive")


def _usable_retrieval_time(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    timestamp = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return value


def _search_hit(hit: Hit, manifest: IndexManifest) -> SearchHit:
    return SearchHit(
        _ncit_concept(hit.record, manifest),
        hit.score,
        hit.rank,
        hit.matched_on,
        {"bm25": hit.lexical, "vector": hit.vector},
    )


def _require_expected(
    manifest: IndexManifest, requested_release: str | None, build_id: str | None
) -> None:
    """Refuse another build than the caller expects.

    Not the package's pin: that one also answers from the build kept for a rollback.
    """
    if build_id is not None and build_id != manifest.build_id:
        raise PlatformError(
            "cursor_expired",
            "The active index build changed. Restart the search against the active build.",
            cursorRelease=requested_release or manifest.release_version,
            currentRelease=manifest.release_version,
        )
    if requested_release is not None and requested_release != manifest.release_version:
        raise index_release_error(requested_release, manifest.release_version)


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
    """Serve reads from the local store; operators open theirs with `indexing.open_index`."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._reader = open_semantic_index(data_dir)
        self._searcher: SemanticIndex | None = None
        # A data directory or store that cannot be used stops the start, not the first search.
        manifest = None
        with suppress(NoActiveIndexError), missing_store_is_inactive():
            manifest = self._reader.get_active_manifest()
        # Without an index the server starts and is ready, so an update would lose search unseen.
        if manifest is None and (data_dir / _EARLIER_STORE_NAME).is_file():
            emit(
                _logger,
                logging.WARNING,
                "index_from_earlier_version",
                earlierIndex=_EARLIER_STORE_NAME,
                expectedIndex=STORE_NAME,
            )

    def _index_for(self, provider: EmbeddingProvider) -> SemanticIndex:
        """One handle for each provider in use, so that a build's rows are counted only once."""
        searcher = self._searcher
        if searcher is None or searcher.provider is not provider:
            searcher = self._searcher = open_semantic_index(self._data_dir, provider)
        return searcher

    def get_active_manifest(self) -> IndexManifest | None:
        try:
            with missing_store_is_inactive():
                manifest = self._reader.get_active_manifest()
        except NoActiveIndexError:
            return None
        return manifest_record(manifest) if manifest else None

    def verify_active(
        self, provider: EmbeddingProvider, *, require_search_modes: bool = False
    ) -> IndexManifest:
        with missing_store_is_inactive():
            readiness = self._index_for(provider).verify_active()
        manifest = manifest_record(readiness.manifest)
        if require_search_modes:
            missing = tuple(
                public
                for public, mode in (("semantic", "vector"), ("hybrid", "hybrid"))
                if mode not in readiness.modes
            )
            if missing:
                raise IndexSearchModesError(missing)
        return manifest

    def get_concept_snapshot(self, code: str) -> tuple[IndexManifest | None, NcitConcept | None]:
        try:
            with missing_store_is_inactive():
                snapshot = self._reader.get_record_snapshot(code)
        except NoActiveIndexError:
            return None, None
        manifest = manifest_record(snapshot.manifest)
        return manifest, _ncit_concept(snapshot.record, manifest) if snapshot.record else None

    def _check_active_search_identity(
        self, requested_release: str | None, build_id: str | None
    ) -> IndexManifest:
        active = self.get_active_manifest()
        if active is None:
            raise NoActiveIndexError("No active NCIt index is available")
        _require_expected(active, requested_release, build_id)
        return active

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
        condition = (
            Filter()
            if retired_status is None
            else Filter(any_of={STATUS_ATTRIBUTE: (retired_status,)})
        )
        if build_id is None:
            return self._first_page(
                query,
                embedding_provider,
                limit,
                mode,
                requested_release,
                offset,
                condition,
            )

        # A continuation is bound to the build that produced its cursor.
        active = self._check_active_search_identity(requested_release, build_id)
        expected_release = requested_release or active.release_version
        try:
            with _one_search_at_a_time():
                current = self._check_active_search_identity(expected_release, build_id)
                _require_expected(current, expected_release, active.build_id)
                page = self._index_for(embedding_provider).search_page(
                    query, limit=limit, mode=_MODES[mode], offset=offset, condition=condition
                )
        except IndexQueryError as error:
            raise InputValidationError(str(error), "query") from None
        except IndexCompatibilityError, IndexStateError:
            # A replacement model, or the removal of the build that is read, can fail before the
            # engine returns the page's manifest.
            current = self._check_active_search_identity(expected_release, build_id)
            _require_expected(current, expected_release, active.build_id)
            raise
        manifest = manifest_record(page.manifest)
        _require_expected(manifest, expected_release, build_id)
        _require_expected(manifest, expected_release, active.build_id)
        return [_search_hit(hit, manifest) for hit in page.hits], page.total, manifest

    def _first_page(
        self,
        query: str,
        embedding_provider: EmbeddingProvider,
        limit: int,
        mode: str,
        requested_release: str | None,
        offset: int,
        condition: Filter,
    ) -> tuple[list[SearchHit], int, IndexManifest]:
        for attempt in range(2):
            result = self._first_page_attempt(
                query,
                embedding_provider,
                limit,
                mode,
                requested_release,
                offset,
                condition,
                can_retry=attempt == 0,
            )
            if result is not None:
                return result
        raise AssertionError("The first-page retry loop ended without a result or exception")

    def _first_page_attempt(
        self,
        query: str,
        embedding_provider: EmbeddingProvider,
        limit: int,
        mode: str,
        requested_release: str | None,
        offset: int,
        condition: Filter,
        *,
        can_retry: bool,
    ) -> tuple[list[SearchHit], int, IndexManifest] | None:
        active: IndexManifest | None = None
        try:
            with _one_search_at_a_time():
                # The turn owns the initial build choice for a page without a cursor.
                active = self._check_active_search_identity(requested_release, None)
                expected_release = requested_release or active.release_version
                page = self._index_for(embedding_provider).search_page(
                    query, limit=limit, mode=_MODES[mode], offset=offset, condition=condition
                )
                manifest = manifest_record(page.manifest)
                _require_expected(manifest, expected_release, active.build_id)
        except IndexQueryError as error:
            raise InputValidationError(str(error), "query") from None
        except (IndexCompatibilityError, IndexStateError, PlatformError) as error:
            if self._can_retry_first_page(error, active, requested_release, can_retry):
                return None
            raise
        return [_search_hit(hit, manifest) for hit in page.hits], page.total, manifest

    def _can_retry_first_page(
        self,
        error: IndexCompatibilityError | IndexStateError | PlatformError,
        active: IndexManifest | None,
        requested_release: str | None,
        can_retry: bool,
    ) -> bool:
        if not can_retry or active is None:
            return False
        if isinstance(error, PlatformError) and error.code != "cursor_expired":
            return False
        current = self.get_active_manifest()
        if current is None:
            raise NoActiveIndexError("No active NCIt index is available") from None
        return self._same_release_replacement(active, current, requested_release)

    @staticmethod
    def _same_release_replacement(
        active: IndexManifest, current: IndexManifest, requested_release: str | None
    ) -> bool:
        if requested_release is not None and current.release_version != requested_release:
            raise index_release_error(requested_release, current.release_version) from None
        return current.build_id != active.build_id
