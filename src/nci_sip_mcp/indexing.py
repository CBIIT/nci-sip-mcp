"""NCIt source adapter and local operator factory, separate from the MCP read port."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any, cast

from terminology_semantic_index import evaluation, evaluation_sets
from terminology_semantic_index.embeddings import EmbeddingProvider
from terminology_semantic_index.index import LocalIndex
from terminology_semantic_index.ingest import (
    DuplicateKeyError,
    IngestError,
    SourcePage,
    SourceRecord,
    SourceRelease,
    reconcile_pages,
)
from terminology_semantic_index.records import Concept, IndexManifest

from .audit import emit
from .context import Context
from .errors import InputValidationError
from .evs import EVSClient, EVSResponseError, normalize_concept, object_list
from .index_adapter import index_event, manifest_record
from .index_errors import IndexCompatibilityError
from .release import ReleaseContext
from .validation import MAX_INDEX_SEARCH_LIMIT, NCIT_CODE_RE, validate_search

logger = logging.getLogger(__name__)


def evaluation_options(
    modes: Iterable[str] = ("bm25", "vector", "hybrid"),
    limit: int = 10,
    *,
    build_id: str | None = None,
) -> evaluation.EvaluationOptions:
    if type(limit) is int and limit > MAX_INDEX_SEARCH_LIMIT:
        raise InputValidationError(
            f"Search limit must be between 1 and {MAX_INDEX_SEARCH_LIMIT}", "limit"
        )
    return evaluation.EvaluationOptions(modes, limit, build_id)


def evaluate_retrieval(
    index: LocalIndex,
    provider: EmbeddingProvider,
    queries: Iterable[evaluation_sets.GoldQuery],
    *,
    options: evaluation.EvaluationOptions,
) -> list[evaluation.EvaluationResult]:
    """Keep MCP search errors structured without catching errors raised by the index."""
    gold = tuple(queries)
    for mode in options.modes:
        for query in gold:
            validate_search(query.query, options.limit, mode, maximum=MAX_INDEX_SEARCH_LIMIT)
    return evaluation.evaluate_retrieval(index, provider, gold, options=options)


def open_index(data_dir: Path) -> LocalIndex:
    """Open local operator storage separately from the serving read port."""
    return LocalIndex(data_dir, on_event=index_event)


def stored_concept(raw: dict[str, Any], date: str | None) -> Concept:
    """Project the NCIt payload into the existing schema-6 stored record."""
    return Concept(**asdict(normalize_concept(raw, date, "active_cache")))


def full_build(context: Context, release: ReleaseContext) -> tuple[IndexManifest, int]:
    """Reconcile a pinned download before opening operator storage.

    Returns the build and how many evidence lists EVS sent as null. They count as empty, so the
    number shows a gap that the stored records cannot.
    """
    identity = SourceRelease(release.terminology, release.version, release.date)
    null_lists = 0

    def read_page(cursor: str | None) -> SourcePage:
        nonlocal null_lists
        page = _source_page(context.evs, release, identity, cursor)
        null_lists += sum(_null_lists(record.payload) for record in page.records)
        return page

    try:
        with reconcile_pages(
            identity, read_page, progress=partial(_progress, release.version)
        ) as records:
            built = open_index(context.settings.data_dir).build(
                (stored_concept(record.payload, release.date) for record in records),
                release.date,
                context.embedding_provider,
                expected_release_version=release.version,
                build_kind="production",
            )
            return built, null_lists
    except DuplicateKeyError:
        raise EVSResponseError(
            "EVS index pages contain a duplicate code and omit content; retry the build"
        ) from None
    except IngestError as error:
        raise EVSResponseError(f"EVS {error}") from None


def build_result(context: Context, built: IndexManifest) -> dict[str, object]:
    """Report a finished build; evaluate it first when it is a production build."""
    if built.build_kind == "production":
        built = evaluation.evaluate_build(
            open_index(context.settings.data_dir),
            context.embedding_provider,
            evaluation_sets.production_set(),
            built.build_id,
        )
        return {
            "buildId": built.build_id,
            "manifest": manifest_record(built).to_result(),
            "evaluation": built.evaluation_report,
        }
    return {"buildId": built.build_id, "manifest": manifest_record(built).to_result()}


def evaluation_result(context: Context, build_id: str | None) -> dict[str, object]:
    """Gate a production build with the versioned queries; only measure a sample or legacy one."""
    index = open_index(context.settings.data_dir)
    dataset = evaluation_sets.production_set()
    codes = {code for gold in dataset.queries for code in gold.expected_codes}
    manifest, missing = index.evaluation_inputs(build_id, codes, requested_source="ncit")
    build_id = manifest.build_id
    if manifest.build_kind not in {"sample", "legacy"}:
        evaluated = evaluation.evaluate_build(index, context.embedding_provider, dataset, build_id)
        return cast("dict[str, object]", evaluated.evaluation_report)
    results = evaluate_retrieval(
        index,
        context.embedding_provider,
        dataset.queries,
        options=evaluation_options(build_id=build_id),
    )
    return {
        "build_id": build_id,
        "evaluation_version": dataset.version,
        "gate_applies": False,
        "results": [result.to_dict() for result in results],
        "gold_codes_not_indexed": missing,
    }


def _progress(release: str, pages: int, concepts: int, total: int) -> None:
    emit(
        logger,
        logging.INFO,
        "index_download_progress",
        pages=pages,
        concepts=concepts,
        total=total,
        release=release,
    )


def _source_page(
    evs: EVSClient, release: ReleaseContext, identity: SourceRelease, cursor: str | None
) -> SourcePage:
    offset = int(cursor) if cursor is not None else 0
    total, rows = evs.get_index_page(release, offset)
    end = offset + len(rows)
    return SourcePage(
        identity,
        tuple(_source_record(raw, identity) for raw in rows),
        total,
        str(end) if end < total else None,
        expected_count=min(1000, total - offset),
    )


def _null_lists(raw: Mapping[str, object]) -> int:
    fields = ("properties", "definitions", "synonyms")
    return sum(field in raw and raw[field] is None for field in fields)


def _ncit_key(raw: dict[str, object]) -> str:
    code = raw.get("code")
    name = raw.get("name")
    if not isinstance(code, str) or not NCIT_CODE_RE.fullmatch(code):
        raise EVSResponseError("EVS index page contains a missing or invalid NCIt code")
    if not isinstance(name, str) or not name.strip():
        raise EVSResponseError("EVS index page contains a missing preferred name")
    return code


def _source_record(raw: dict[str, Any], release: SourceRelease) -> SourceRecord:
    code = _ncit_key(raw)
    if raw.get("version") != release.version or raw.get("terminology") != release.source:
        raise IndexCompatibilityError("Concept payload release did not match the selected release")
    # Refuse malformed evidence before storage opens; derive the index fields only when writing.
    object_list(raw, "properties")
    for field, text_key in (("definitions", "definition"), ("synonyms", "name")):
        for item in object_list(raw, field):
            text = item.get(text_key)
            # EVS normalization drops falsy text values; leave the raw payload unchanged.
            if text and not isinstance(text, str):
                raise EVSResponseError(f"EVS index page contains non-text {field}")
    return SourceRecord(code, (), payload=raw)
