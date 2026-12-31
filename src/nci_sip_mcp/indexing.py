"""NCIt source adapter and local operator factory, separate from the MCP read port."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from terminology_semantic_index import evaluation_sets
from terminology_semantic_index.catalog import Embedding, Manifest
from terminology_semantic_index.engine import SemanticIndex
from terminology_semantic_index.ingest import (
    SourceRecord,
    SourceRelease,
)
from terminology_semantic_index.profile import Profile, TextKind, TextPolicy
from terminology_semantic_index.results import BuildStatus
from terminology_semantic_index.words import is_blank, is_storable

from . import release_archive
from .audit import emit
from .config import EVS_FTP_VARIABLE
from .context import Context
from .errors import PlatformError
from .evs import EVSResponseError, normalize_concept, object_list, verify_concept_flags
from .http_client import HttpClient
from .index_adapter import (
    STATUS_ATTRIBUTE,
    manifest_record,
    missing_store_is_inactive,
    open_semantic_index,
)
from .index_errors import (
    IndexCompatibilityError,
    IndexEvaluationError,
    IndexStateError,
    IndexStorageError,
    NoActiveIndexError,
)
from .models import NcitConcept
from .release import ReleaseContext
from .validation import NCIT_CODE_RE, release_value

logger = logging.getLogger(__name__)

# Which texts a build holds and what each is used for, in order of priority. Its digest is part of
# every evaluation set: a change here, also of the policy name, needs newly measured floors.
PROFILE = Profile(
    kinds=(
        TextKind(name="name", required=True, single=True, exact=True),
        TextKind(name="synonym"),
        TextKind(name="definition"),
    ),
    policies={"ncit": TextPolicy(name="nci-sip-mcp-fields-1")},
    attributes=(STATUS_ATTRIBUTE,),
)
_PRODUCTION_SET = Path(__file__).with_name("data") / "ncit-26.11e-sapbert-mcp-v1.json"


def production_set() -> evaluation_sets.EvaluationSet:
    """The shipped engineering calibration for full NCIt 26.11e with SapBERT."""
    return evaluation_sets.load_set(_PRODUCTION_SET)


def open_index(context: Context) -> SemanticIndex:
    """Open local operator storage separately from the serving read port."""
    return open_semantic_index(context.settings.data_dir, context.embedding_provider)


def source_release(release: ReleaseContext) -> SourceRelease:
    return SourceRelease(release.terminology, release.version, release.date)


def _concept_texts(concept: NcitConcept) -> tuple[tuple[str, Any], ...]:
    """The texts of a concept with their kinds. EVS text that no store can hold is refused."""
    texts = (
        ("name", concept.preferred_name),
        *(("synonym", item["name"]) for item in object_list(concept.evidence, "synonyms")),
        *(
            ("definition", item["definition"])
            for item in object_list(concept.evidence, "definitions")
        ),
    )
    if not all(is_storable(text) for _, text in texts if isinstance(text, str)):
        raise EVSResponseError(f"EVS concept {concept.code} contains text that cannot be indexed")
    return texts


def index_record(
    raw: dict[str, Any], release: SourceRelease, retrieved_at: str | None = None
) -> SourceRecord:
    """One NCIt concept: its texts for the index, its unchanged payload and when it was read."""
    if raw.get("version") != release.version or raw.get("terminology") != release.source:
        raise IndexCompatibilityError("Concept payload release did not match the selected release")
    concept = normalize_concept(raw, release.date, "active_cache", retrieved_at)
    status = raw.get("conceptStatus")
    if isinstance(status, str) and not is_storable(status):
        raise EVSResponseError(f"EVS concept {concept.code} has a status that cannot be indexed")
    return SourceRecord(
        concept.code,
        _concept_texts(concept),
        payload={"retrievedAt": concept.retrieved_at, "raw": raw},
        attributes={STATUS_ATTRIBUTE: (status,)} if isinstance(status, str) else {},
    )


def upsert_sample(
    context: Context, readings: Iterable[tuple[dict[str, Any], str]], release: ReleaseContext
) -> Manifest:
    """Add concepts to the active sample, or start one, and activate the result."""
    refuse_sample_beside_production(context)  # again: a build can have begun since the first check
    identity = source_release(release)
    return open_index(context).upsert_records(
        [_source_record(raw, identity, retrieved_at) for raw, retrieved_at in readings],
        [identity],
        PROFILE,
    )


def refuse_sample_beside_production(context: Context) -> None:
    """Activating a sample would delete a production build that is, or soon will be, waiting."""
    for build in _listed_builds(open_index(context)):
        running = build.state == "building" and not build.abandoned
        if build.manifest.kind == "production" and (running or build.state == "complete"):
            state = " (still running; not listed by index-builds)" if running else ""
            raise PlatformError(
                "internal_error",
                "A sample cannot be built in the data directory of production build "
                f"{build.manifest.build_id}{state}; the index was not changed. "
                "Set NCI_SIP_DATA_DIR to a separate directory for samples and rerun.",
            )


def archive_build(
    context: Context, release: str, expected_sha256: str | None
) -> tuple[Manifest, release_archive.Origin, int]:
    """Build the named release from its stated OWL archive, without activating it.

    Returns the build, where its records came from, and how many concepts the file marks
    `owl:deprecated` without the retired status, which stay active (#1475 rule b).
    """
    archive, origin = release_archive.download(_archive_client(context), release, expected_sha256)
    with archive:
        declared = release_archive.header(archive)
        if declared.version != release:
            candidate = release_value(declared.version)
            served = (
                candidate
                if candidate is not None and context.evs.http._redact(candidate) == candidate
                else None
            )
            details = (
                {"requested": release, "served": [served], "source": "evs"}
                if served is not None
                else {"requested": release, "withheld": ["served"], "source": "evs"}
            )
            message = (
                f"The archive requested as NCIt release {release} declares release {served}, "
                "which does not match. Nothing was imported and the working index is unchanged."
                if served is not None
                else f"The archive requested as NCIt release {release} declares a release value "
                "that cannot be reported safely. Nothing was imported and the working index is "
                "unchanged."
            )
            raise PlatformError(
                "release_mismatch",
                message,
                **details,
            )
        identity = SourceRelease("ncit", release, declared.date)
        deprecated = [0]
        records = (
            _file_record(raw, identity, origin, deprecated)
            for raw in release_archive.concepts(archive, declared)
        )
        built = open_index(context).build(records, [identity], PROFILE, kind="production")
    return built, origin, deprecated[0]


def _archive_client(context: Context) -> HttpClient:
    url = context.settings.evs_ftp_url
    if not url:
        raise PlatformError(
            "invalid_request",
            f"Set {EVS_FTP_VARIABLE} to the EVS file server or its mirror; fixture mode has no "
            "default.",
            parameter=EVS_FTP_VARIABLE,
        )
    return HttpClient(
        url,
        label="EVS",
        user_agent=context.evs.http.user_agent,
        timeout_seconds=context.settings.timeout_seconds,
        max_attempts=1,
        retry_backoff_seconds=0,
        max_response_bytes=release_archive.MAX_ARCHIVE_BYTES,
        size_bound="MAX_ARCHIVE_BYTES",
        request_policy=context.evs.http.request_policy,
    )


def _file_record(
    raw: release_archive.FileRecord,
    release: SourceRelease,
    origin: release_archive.Origin,
    deprecated: list[int],
) -> SourceRecord:
    """A file record with its texts; it imitates no EVS REST reply."""
    _ncit_key(raw)
    concept = normalize_concept(raw, release.date, "active_cache")
    if raw.get("deprecated") and raw["active"]:
        deprecated[0] += 1
    found = raw.get("statuses")
    statuses = tuple(map(str, found)) if isinstance(found, list) else ()
    return SourceRecord(
        concept.code,
        _concept_texts(concept),
        payload={"retrievedAt": concept.retrieved_at, "raw": raw, "origin": origin.to_dict()},
        attributes={STATUS_ATTRIBUTE: statuses} if statuses else {},
    )


def _listed_builds(index: SemanticIndex) -> tuple[BuildStatus, ...]:
    """Every build in the store, whatever its state; none before the first build."""
    try:
        with missing_store_is_inactive():
            return index.list_builds()
    except NoActiveIndexError:
        return ()


def _completed_builds(index: SemanticIndex) -> list[BuildStatus]:
    return [build for build in _listed_builds(index) if build.state == "complete"]


def _selected_build(index: SemanticIndex, build_id: str | None) -> BuildStatus:
    """The named completed NCIt build, or the active one."""
    for build in _completed_builds(index):
        if build.active if build_id is None else build.manifest.build_id == build_id:
            manifest_record(build.manifest)  # refuses another source
            return build
    if build_id is None:
        raise NoActiveIndexError("No active NCIt index is available")
    raise IndexStateError("Unknown build; list available builds with index-builds.")


def list_builds(context: Context) -> list[dict[str, object]]:
    """Completed builds as operator records, with the evaluation under this server's ranking."""
    index = open_index(context)
    ranking = index.ranking.identity(index.store.ranking)
    return [_build_result(build, ranking) for build in _completed_builds(index)]


def _build_result(build: BuildStatus, ranking: str) -> dict[str, object]:
    # A build of any source is listed, for diagnosis; only NCIt builds can be used.
    manifest = build.manifest
    release = manifest.releases[0]
    embedding, counts = manifest.embedding, manifest.counts
    return {
        "build_id": manifest.build_id,
        "active": build.active,
        "build_kind": manifest.kind,
        "terminology": release.source,
        "release_version": release.version,
        "release_date": release.date,
        "embedding_provider": embedding and embedding.provider,
        "embedding_model": embedding and embedding.model,
        "embedding_revision": embedding and embedding.revision,
        "embedding_dimensions": embedding and embedding.dimensions,
        "concept_count": counts and counts.records,
        "built_at": manifest.started_at,
        "admitted": build.admitted,
        # What `evaluate` measured on a sample is no evaluation: no floors apply to it.
        "evaluation_report": build.reports.get(ranking) if manifest.kind == "production" else None,
    }


def activate(context: Context, build_id: str) -> dict[str, object]:
    """Serve a completed NCIt build; name the builds it deletes and those still to be deleted.

    `deletedBuilds` includes completed builds left over from an earlier activation. It compares
    two readings of the store, so it is best effort: a command that runs at the same time can
    change it. It is left out when the second reading fails, because the activation is done by
    then and must be reported.
    """
    index = open_index(context)
    _selected_build(index, build_id)
    before = {
        build.manifest.build_id
        for build in _listed_builds(index)
        if build.state in {"complete", "superseded"}
    }
    activation = index.activate(build_id)
    result = _built(activation.manifest) | {"pendingRemoval": list(activation.pending)}
    try:
        after = {build.manifest.build_id for build in _listed_builds(index)}
    except IndexStorageError:
        emit(logger, logging.WARNING, "index_deleted_builds_unknown", build_id=build_id)
        return result
    return result | {"deletedBuilds": sorted(before - after - set(activation.pending))}


def rebuild(context: Context, build_id: str) -> dict[str, object]:
    """Embed the stored concepts of a completed NCIt build again, as a new inactive build."""
    index = open_index(context)
    _selected_build(index, build_id)
    return build_result(context, index.rebuild(build_id))


def _built(manifest: Manifest) -> dict[str, object]:
    return {"buildId": manifest.build_id, "manifest": manifest_record(manifest).to_result()}


def build_result(context: Context, built: Manifest) -> dict[str, object]:
    """Report a finished build; evaluate it first when it is a production build."""
    if built.kind != "production":
        return _built(built)
    return _built(built) | {"evaluation": _passed_evaluation(open_index(context), built.build_id)}


def _passed_evaluation(index: SemanticIndex, build_id: str) -> dict[str, object]:
    """The report of a production build. A failed one is an error; the store keeps its report."""
    report = dict(index.evaluate(build_id, production_set()))
    if not report["passed"]:
        raise IndexEvaluationError(f"Build {build_id} did not pass its evaluation.")
    return report


def evaluation_result(context: Context, build_id: str | None) -> dict[str, object]:
    """Gate a production build with the versioned queries; only measure a sample."""
    index = open_index(context)
    manifest = _selected_build(index, build_id).manifest
    if manifest.kind == "production":
        return _passed_evaluation(index, manifest.build_id)
    judged = _for_measuring(production_set(), index, manifest)
    report = dict(index.evaluate(manifest.build_id, judged))
    # A sample needs no evaluation, so the floors of the full terminology say nothing about it.
    for gate in ("passed", "floors", "score"):
        del report[gate]
    return report | {"gate_applies": False}


def _for_measuring(
    judged: evaluation_sets.EvaluationSet, index: SemanticIndex, manifest: Manifest
) -> evaluation_sets.EvaluationSet:
    """The same questions, bound to a sample's own model and release so that they can be asked."""
    embedding = manifest.embedding
    if embedding is None:
        raise IndexStateError(f"Build {manifest.build_id} is not complete")
    return replace(
        judged,
        test_only=True,
        releases={"ncit": None},
        model=_with_revision(embedding, manifest.build_id),
        profile=manifest.profile.digest,
        ranking=index.ranking.identity(index.store.ranking),
    )


def _with_revision(embedding: Embedding, build_id: str) -> Embedding:
    if embedding.revision is None:
        raise IndexEvaluationError(
            f"Build {build_id} records no revision of its embedding model, so a measurement cannot "
            "name the model. Run `index-rebuild` with a provider that reports one."
        )
    return embedding


def _ncit_key(raw: dict[str, object]) -> None:
    code = raw.get("code")
    name = raw.get("name")
    if not isinstance(code, str) or not NCIT_CODE_RE.fullmatch(code):
        raise EVSResponseError("EVS returned a missing or invalid NCIt code")
    if not isinstance(name, str) or is_blank(name):
        raise EVSResponseError("EVS returned a missing preferred name")


def _source_record(
    raw: dict[str, Any], release: SourceRelease, retrieved_at: str | None = None
) -> SourceRecord:
    _ncit_key(raw)
    verify_concept_flags(raw)
    # Refuse malformed evidence with the field's name, before any storage opens.
    object_list(raw, "properties")
    for field, text_key in (("definitions", "definition"), ("synonyms", "name")):
        for item in object_list(raw, field):
            text = item.get(text_key)
            # EVS normalization drops falsy text values; the raw payload stays unchanged.
            if text and not isinstance(text, str):
                raise EVSResponseError(f"EVS returned non-text {field}")
    return index_record(raw, release, retrieved_at)
