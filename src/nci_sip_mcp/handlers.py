"""Domain handlers shared by the MCP and CLI registry."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from itertools import batched
from typing import Annotated, Any, get_args

from . import cursor as cursors
from . import evs, indexing
from .audit import emit
from .bounds import (
    DEFAULT_MAX_DEPTH,
    DEFAULT_MAX_EDGES,
    DEFAULT_MAX_NODES,
    Budget,
    budgeted,
)
from .catalogue import exclusion_codes
from .content import get_concept
from .context import Context
from .errors import (
    InputValidationError,
    PlatformError,
    is_error_record,
)
from .evs import (
    MAPSETS_PARAMS,
    MAPSETS_PATH,
    TERMINOLOGIES_PATH,
    EVSError,
    EVSResponseError,
    concept_path,
    concepts_by_code,
    mapset_path,
    normalize_concept,
)
from .http_client import UpstreamError, UpstreamUnavailableError
from .index_adapter import index_release_error, manifest_record, results_truncation
from .invocation import error_record
from .models import (
    attribution_of,
    live_provenance,
    live_provenance_envelope,
    release_ref,
    shown_model,
    upstream_origin,
    with_attribution,
)
from .parameters import Cursor, Described, Terminology, count_bound
from .release import (
    ReleaseContext,
    current_release,
    current_terminologies,
    resolve_evs_release,
    served_evs_release,
)
from .results import MapsetEntry, ReleaseFields
from .traversal import (
    select_edge_types,
    traverse_ncit,
)
from .validation import (
    NCIT_RELEASE_FORM,
    SHA256_FORM,
    ConceptInclude,
    Direction,
    EdgeType,
    ReleaseChannel,
    SearchMode,
    bounded,
    validate_channel,
    validate_identifier,
    validate_kind_budget,
    validate_ncit_code,
    validate_ncit_codes,
    validate_search,
    validate_terminology,
    validate_text_target,
    validate_traversal,
)

logger = logging.getLogger(__name__)

# Align with expand_value_set: 1,000 OP-E25 ChEBI rows used 404,114 bytes and 2.26 s on
# 21 Dec 2026, below the 10 MiB cap and 50 s deadline. Remeasure larger rows and the
# combined detail/page call across representative mapsets before raising these limits.
DEFAULT_MAPSET_PAGE_SIZE = 200
MAX_MAPSET_PAGE_SIZE = 1000


def _release(context: Context) -> ReleaseContext:
    """The NCIt release the configured channel names now: resolved for one call, never kept."""

    return resolve_evs_release(context.evs, "ncit", context.settings.release_channel)


def resolve_release(
    context: Context,
    terminology: Terminology,
    channel: Annotated[
        ReleaseChannel | None,
        Described(
            "Release channel of NCIt, monthly or weekly. Leave unset to use the channel the "
            "server is configured with (monthly by default), and for every other terminology."
        ),
    ] = None,
) -> dict[str, Any]:
    """Find the current release of an EVS terminology, for NCIt in its monthly or weekly channel.

    Returns the terminology, version and date of the release, its channel for NCIt only (EVS
    publishes the others without channels, at one latest release), the other versions EVS
    serves in alternatives, and provenance naming the configured EVS listing (servedBy fixture
    in fixture mode, live otherwise). Use it to learn which
    release to name in later calls.

    release_not_available when no single release is latest, in that channel; upstream_unavailable
    when EVS cannot answer. A guessed version is never returned, and discovery is always fresh.
    """

    terminology = validate_terminology(terminology)
    if channel is not None:
        validate_channel(channel)
    selected = current_release(
        context.evs, terminology, context.settings.release_channel, channel
    ).to_dict()
    return selected | {
        "alternatives": _alternatives(context.evs.get_terminologies(), selected),
        "provenance": _release_provenance(context, selected),
    }


def _alternatives(rows: list[dict[str, Any]], selected: ReleaseFields) -> list[str]:
    rows = [row for row in rows if row.get("terminology") == selected["terminology"]]
    alternatives: dict[str, None] = {}
    for row in rows:
        version = row.get("version")
        if not isinstance(version, str) or not version:
            raise EVSResponseError("EVS listed an alternative release without a usable version")
        alternatives[version] = None
    alternatives.pop(selected["version"], None)
    return list(alternatives)


def list_terminologies(context: Context) -> dict[str, Any]:
    """List the terminologies EVS serves, each with its current release.

    No arguments. NCIt is listed at the release of the configured channel (monthly unless set
    otherwise), because EVS can mark both channels latest; every other terminology at its sole
    latest release.

    Returns terminologies, each with its name, release and EVS provenance (servedBy fixture
    in fixture mode, live otherwise), and, where EVS
    sends them, its channel tags, the status value that marks a retired concept
    (retiredStatusValue) and its licence text as the provenance's attribution. Use it to see what
    can be read, at which release, and whether retired concepts can be told apart.

    release_not_available when the current release of any one listed terminology is ambiguous
    or missing: the whole listing fails closed rather than omit that terminology or guess its
    release, so one terminology's metadata fault also hides the others; upstream_unavailable
    when EVS cannot answer, an empty listing included (it is unusable metadata, reported with
    its HTTP status and attempt count). No release is invented.
    """

    rows = current_terminologies(context.evs.get_terminologies(), context.settings.release_channel)
    return {"terminologies": [_terminology(context, row) for row in rows]}


def list_mapsets(context: Context) -> dict[str, object]:
    """List the whole current EVS mapset catalogue in EVS order. No arguments.

    Each mapset carries its code, name, version and EVS provenance, plus active and terminology
    when supplied. Mapset versions are not NCIt releases. This call does not select or change
    the session's NCIt release pin. An empty catalogue returns [] with result provenance;
    an unavailable or unusable EVS response returns upstream_unavailable.
    """

    rows = context.evs.get_mapsets()
    uri = context.evs.uri(MAPSETS_PATH, MAPSETS_PARAMS)
    if not rows:
        return {"mapsets": [], "provenance": live_provenance(None, "evs_rest", uri=uri)}
    return {"mapsets": [_mapset(row, uri) for row in rows]}


def list_mapset_entries(
    context: Context,
    mapsetCode: Annotated[str, Described("The exact mapset code from the EVS catalogue.")],  # noqa: N803
    limit: Annotated[
        int, count_bound("Most entries on a page.", DEFAULT_MAPSET_PAGE_SIZE, MAX_MAPSET_PAGE_SIZE)
    ] = DEFAULT_MAPSET_PAGE_SIZE,
    cursor: Cursor = None,
) -> dict[str, object]:
    """List one unfiltered page of a mapset in EVS order, without selecting an NCIt release.

    Returns entries, the mapset code and its verbatim detail version, and totalKnown if EVS
    gave a total. Each entry keeps its EVS fields and carries provenance without a release.
    nextCursor continues the same mapset and applied limit. A different mapset
    version expires the cursor; restart without it. A continued page is not truncated. If an
    error or shared bound prevents reading a verified page, no partial entries are returned.
    """
    size = bounded(limit, MAX_MAPSET_PAGE_SIZE, "limit")
    args = {"tool": "list_mapset_entries", "mapsetCode": mapsetCode, "limit": size}
    position = cursors.decode(cursor, args, fingerprinted=True)
    detail_path, page_path = _entry_paths(context, mapsetCode, position.offset, size)
    detail = context.evs.get_mapset_detail(detail_path)
    version = detail.get("version")
    if detail.get("code") != mapsetCode or not isinstance(version, str) or not version:
        raise EVSResponseError("EVS did not give the requested mapset's identity and version")
    fingerprint = cursors.list_fingerprint([version])
    if cursor is not None and position.fingerprint != fingerprint:
        raise PlatformError(
            "cursor_expired", "The mapset version changed. Restart without a cursor."
        )
    page = context.evs.get_mapset_entries(page_path, mapsetCode, position.offset, size)
    return _entry_page(
        context,
        page_path,
        detail_path,
        detail,
        page,
        version,
        position,
        size,
        args,
        fingerprint,
    )


def _entry_paths(context: Context, code: str, offset: int, size: int) -> tuple[str, str]:
    if code in {"", ".", ".."}:
        raise InputValidationError("Use a mapset code from the EVS catalogue", "mapsetCode")
    detail = mapset_path(code)
    page = detail + "/maps"
    validate_text_target(
        context.evs.uri(page, {"fromRecord": offset, "pageSize": size}), "mapsetCode"
    )
    return detail, page


def _entry_page(
    context: Context,
    page_path: str,
    detail_path: str,
    detail: dict[str, object],
    page: tuple[list[dict[str, object]], int | None, str | None],
    version: str,
    position: cursors.Position,
    size: int,
    args: dict[str, object],
    fingerprint: str,
) -> dict[str, object]:
    rows, total, attribution = page
    page_uri = context.evs.uri(page_path, {"fromRecord": position.offset, "pageSize": size})
    identity = {"sourceUri": context.evs.uri(detail_path), "record": detail}
    result: dict[str, object] = {
        "mapsetCode": args["mapsetCode"],
        "mapsetVersion": version,
        "entries": [_mapset_entry(row, identity, page_uri, attribution) for row in rows],
    }
    if not rows:
        result["provenance"] = live_provenance(
            None, "evs_rest", uri=page_uri, upstream={"mapset": identity}, attribution=attribution
        )
    following = position.offset + len(rows)
    if total is not None:
        result["totalKnown"] = total
    if following < total if total is not None else len(rows) == size:
        result["nextCursor"] = cursors.encode(args, following, fingerprint=fingerprint)
    return result


def _mapset_entry(
    row: dict[str, object], identity: dict[str, object], uri: str, attribution: str | None
) -> MapsetEntry:
    provenance = live_provenance_envelope(
        None,
        "evs_rest",
        uri=uri,
        upstream={"mapset": identity, "entry": row},
        attribution=attribution_of(row, "evs") or attribution,
    ).without_release()
    # Keep EVS fields untouched; only the outer provenance key belongs to the server.
    return MapsetEntry(
        provenance=provenance, **{key: value for key, value in row.items() if key != "provenance"}
    )


def _mapset(row: dict[str, object], uri: str) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, kind in (
        ("code", str),
        ("name", str),
        ("version", str),
        ("active", bool),
        ("terminology", str),
    ):
        if key not in row and key in ("active", "terminology"):
            continue
        if not isinstance(row.get(key), kind):
            raise EVSResponseError(f"EVS mapset catalogue has a missing or malformed {key}")
        fields[key] = row[key]
    fields["provenance"] = live_provenance(
        None, "evs_rest", uri=uri, upstream=row, attribution=attribution_of(row, "evs")
    )
    return fields


def _terminology(context: Context, row: dict[str, Any]) -> dict[str, Any]:
    metadata = row.get("metadata")
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        raise EVSResponseError("EVS listed a terminology with malformed metadata")
    provenance = with_attribution(_release_provenance(context, row), metadata, "evs")
    item = {
        "terminology": row["terminology"],
        "release": row["version"],
        "provenance": provenance | {"upstream": upstream_origin(row)},
    }
    # Passed through as EVS sends them; absent where it sends none.
    if row.get("tags") is not None:
        item["tags"] = _text_mapping(row["tags"], "tags")
    retired = metadata.get("retiredStatusValue")
    if retired is not None:
        if not isinstance(retired, str):
            raise EVSResponseError("EVS listed a terminology with a malformed retiredStatusValue")
        item["retiredStatusValue"] = retired
    return item


def _text_mapping(value: Any, name: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(text, str) for key, text in value.items()
    ):
        raise EVSResponseError(f"EVS listed a terminology with malformed {name}")
    return value


def release_info(context: Context) -> dict[str, Any]:
    """Report the EVS API version, the configured channel's NCIt release and the local index.

    The call succeeds even when EVS cannot be reached: `evs_api` and
    `selected_release` (the release the configured channel names, monthly by
    default) then hold an error object, and the report has no `provenance`, which
    otherwise names the selected release. A selected release contains `terminology`,
    `channel`, `version` and `date`; its pinned request path is internal. `active_index` is
    null until an index has been built. `embedding.active_index_compatible`
    says whether the CLI search can use the index: it is false when there is
    none or when it was built with other embedding settings."""

    def evs_status(fetch: Callable[[], Mapping[str, Any]]) -> Mapping[str, Any]:
        try:
            return fetch()
        except (EVSError, UpstreamError, PlatformError) as exc:
            return error_record(exc)

    manifest = context.index.get_active_manifest()
    selected = evs_status(lambda: _release(context).to_dict())
    report = {
        "evs_api": evs_status(context.evs.get_api_version),
        "selected_release": selected,
        "active_index": manifest.to_result() if manifest else None,
        "embedding": {
            "provider": context.embedding_provider.name,
            "model": shown_model(context.embedding_provider.model),
            "active_index_compatible": bool(
                manifest
                and manifest.embedding_matches(
                    context.embedding_provider.name, context.embedding_provider.model
                )
            ),
        },
    }
    # The report is dated and attributed by the release it selected, so there is none to
    # name when EVS could not say.
    if is_error_record(selected):
        return report
    return report | {"provenance": _release_provenance(context, selected)}


def _release_provenance(context: Context, selected: Mapping[str, Any]) -> dict[str, Any]:
    """The provenance of the release report: the selected release, read from EVS now."""

    return live_provenance(
        release_ref(selected["terminology"], selected["version"], selected.get("date")),
        "evs_rest",
        uri=context.evs.uri(TERMINOLOGIES_PATH),
    )


def _fetch_for_index(
    context: Context, codes: list[str], release: ReleaseContext
) -> dict[str, tuple[dict[str, Any], str]]:
    """Keep each payload with its batch's arrival time until all codes are accounted for."""

    found: dict[str, tuple[dict[str, Any], str]] = {}
    for batch in batched(codes, context.settings.index_batch_size, strict=False):
        rows = context.evs.get_concepts_by_codes(batch, release=release)
        retrieved_at = evs.utc_now_iso()
        for code, raw in concepts_by_code(rows, batch).items():
            found[code] = raw, retrieved_at
    return found


def index_codes(context: Context, codes: list[str]) -> dict[str, Any]:
    """Index a small list of NCIt codes from the configured channel's current release.

    A concept without a boolean `active` flag leaves the active index unchanged.
    """

    normalized_codes = validate_ncit_codes(codes)
    indexing.refuse_sample_beside_production(context)  # before any request to EVS
    release = _release(context)
    found = _fetch_for_index(context, normalized_codes, release)
    missing_codes = [code for code in normalized_codes if code not in found]
    if missing_codes:
        raise PlatformError(
            "not_found",
            f"NCIt release {release.version} has no concept {', '.join(missing_codes)}; "
            "the index was not changed. Remove the codes, or check them against that release.",
            identifiers=missing_codes,
        )
    manifest = manifest_record(indexing.upsert_sample(context, found.values(), release))
    emit(
        logger,
        logging.INFO,
        "index_build_complete",
        release=manifest.release_version,
        concepts=manifest.concept_count,
    )
    return manifest.to_result()


def index_build(
    context: Context, release: str | None = None, sha256: str | None = None
) -> dict[str, Any]:
    """Build and evaluate all NCIt from the stated OWL archive of `release`, without activation.

    `release` names the NCIt release, such as 26.12d; it is required. The archive is read from
    `archive/<release>_Release/Thesaurus.OWL.zip` under `NCI_SIP_EVS_FTP_URL`, never from the
    alias of the latest release, and no EVS REST request is made. A reply that is not a complete
    ZIP, or a file that declares another release, is refused. `sha256`, when given, must equal the
    archive's SHA-256 in lowercase hexadecimal; the digest is always recorded in the result and in
    the provenance of each concept, beside the archive and member.
    Because the controlled transport does not support streaming archive bodies, the build is
    refused before a network request whenever a caller request policy is active.
    `deprecatedWithoutRetiredStatus` counts the concepts
    the file marks deprecated that stay active, having no Retired_Concept status.
    """
    if release is None:
        raise InputValidationError("index-build needs --release, such as 26.12d", "release")
    validate_identifier(release, NCIT_RELEASE_FORM, "release")
    if sha256 is not None:
        validate_identifier(sha256, SHA256_FORM, "sha256")
    built, origin, deprecated = indexing.archive_build(context, release, sha256)
    result = indexing.build_result(context, built)
    manifest = result["manifest"]
    if isinstance(manifest, dict):
        manifest["provenance"] |= origin.to_dict()
    return result | {"deprecatedWithoutRetiredStatus": deprecated}


def index_builds(context: Context) -> dict[str, Any]:
    """List completed operator snapshots and identify the active build."""
    return {"builds": indexing.list_builds(context)}


def index_rebuild(context: Context, build_id: str) -> dict[str, Any]:
    """Rebuild a coherent NCIt snapshot offline; evaluate new production snapshots."""
    return indexing.rebuild(context, build_id)


def index_activate(context: Context, build_id: str) -> dict[str, Any]:
    """Activate a completed NCIt build; retain the replaced build for rollback.

    When the active build changes, completed builds other than the selected and previous active
    builds are superseded, even if they were never active. Activating any build, including the
    active one, retries unfinished removals. `deletedBuilds` names completed builds now gone,
    including those removed on retry; it is omitted if the store could not be read after
    activation (`index_deleted_builds_unknown`). `pendingRemoval` names builds still awaiting
    deletion (`index_build_removal_pending`). A production build without a passing evaluation is
    refused before activation or cleanup.
    """
    return indexing.activate(context, build_id)


def search(
    context: Context,
    query: str,
    limit: int = 10,
    mode: SearchMode = "hybrid",
    include_raw: bool = False,
) -> dict[str, Any]:
    """Search the locally indexed NCIt concepts by text.

    The index holds only the concepts an operator loaded with the
    `index-sample` or `index-build` CLI commands, all from the NCIt release named
    in the `provenance.release` of its hits. A sample is not all of NCIt; no
    tool here adds to it. `mode` is `hybrid` (0.55 * BM25 + 0.45 * vector), `bm25` or
    `vector`; `limit` is 1 to 100.

    Each entry of `score_components` is min-max normalized over the
    fields scored for this query: the best is 1.0 however poor the match,
    the weakest is 0.0 even when it matches, and when only one field is
    scored, or all tie, they are all 1.0. Exact preferred-name hits score 1
    and win ties, comparing case-insensitively after NFC and whitespace collapsing.
    A component that was not computed
    for a concept (the other one in `bm25` or `vector` mode, or `bm25` for
    a concept without a matching term) is 0.0. Scores therefore order the
    hits of one query and are not comparable across queries. `vector` and
    `hybrid` modes rank by similarity and return up to `limit` concepts
    whether or not anything matches the query; `bm25` returns only
    concepts that share a term with it.

    Each hit's concept shows `active` and `status` when its source supplies them, plus a derived
    `stage` that does not change those fields. `stage` is `retired` for an archive's top-level
    `owl:deprecated=true` mark, a stored EVS property with that value, or `Retired_Concept` status.
    Otherwise, `Obsolete_Concept` and `Deprecated_Concept` give `obsolete` and `deprecated`; then
    `active=false` gives `retired`, and remaining concepts are `active`. Without an active value,
    status or deprecation mark, `stage` is absent. Archive-built indexes use the archive mark;
    REST-built indexes use the stored property, shown only in `raw` when `include_raw` is true.
    Local search makes no extra EVS read, so stage can differ by index source.
    A concept of an index built from a release archive shows `status` for one status value;
    with two or more it has no `status`, and `statuses` lists them all in file order.
    `active` is false exactly when one of them is Retired_Concept.
    Each hit's concept carries a `provenance` record: `source` is
    `evs_index`, `servedBy` is `index` and `retrievedAt` is the time recorded
    for that item; sample records keep their EVS batch arrival time. It has no
    `sourceUri` or `upstream`, which only an upstream read carries. A search
    with no hit carries the `provenance` itself.
    A stored record with missing, blank, or invalid retrieval time is returned without
    `provenance.retrievedAt`
    and with a warning on that concept; the server never assigns the time of this call.
    A first-page command-line search without a named release uses the active index when its turn
    begins; after an eligible failed attempt, its retry uses the index active then, even if the
    release changed.
    `truncation` is `{occurred: false}` unless `limit` left scored concepts
    out; it then names the `results` bound and how many were `omitted`,
    `exact` where that is a count and not a lower bound."""
    query, limit, normalized_mode = validate_search(query, limit, mode)
    hits, total, manifest = context.index.search_page(
        query, context.embedding_provider, limit=limit, mode=normalized_mode
    )
    result: dict[str, Any] = {
        "query": query,
        "mode": normalized_mode,
        "hits": [hit.to_dict(None, include_raw=include_raw) for hit in hits],
        "truncation": results_truncation(total, limit).to_dict(),
    }
    # A result with no item has none to carry the provenance (M3.2).
    if not hits:
        result["provenance"] = manifest.provenance().to_dict()
    return result


def _concept_uri(context: Context, code: str, pinned_terminology: str) -> str:
    """The URL of the concept in the release that the terminology segment pins."""

    return context.evs.uri(concept_path(pinned_terminology, code))


def lookup(
    context: Context, code: str, live_only: bool = False, include_raw: bool = False
) -> dict[str, Any]:
    """Look up one NCIt concept by code (C followed by digits, no leading zero) in configured EVS.

    The request is pinned to the current release of the configured channel
    (`NCI_SIP_RELEASE_CHANNEL`, monthly by default), resolved afresh for this call and
    named by the concept's `provenance.release`; an upstream answer has
    `provenance.source: evs_rest` and `servedBy: fixture` in fixture mode (`live` otherwise), and
    `provenance.upstream` holds the terminology and version EVS gave it. A
    code that release does not contain returns `not_found`. If EVS cannot
    be reached and the concept is in the local index, it is served from
    there instead, with `source: evs_index`, `servedBy: index`, no
    `sourceUri` or `upstream`, and a `fallback` object giving the reason;
    otherwise the call fails with
    `upstream_unavailable`.

    Both live and cached concepts show `active` and `status` when supplied by EVS, plus a derived
    `stage`; a cached concept from a release archive with two or more status values has `statuses`
    instead. The stage does not change these source fields.
    A cached record whose retrieval time is missing, blank, or invalid is returned without
    `provenance.retrievedAt` and with a warning; the server never assigns the time of this call.
    When the local index holds a different release than the current
    one, the call fails with `release_mismatch` for every code, so that
    results from two releases are never mixed. `live_only=true` skips both
    that check and the fallback."""

    code = validate_ncit_code(code)
    manifest, cached = (None, None) if live_only else context.index.get_concept_snapshot(code)
    try:
        release = _release(context)
        if manifest and manifest.release_version != release.version:
            raise index_release_error(
                release.version, manifest.release_version, current_channel=release.channel
            )
        raw = context.evs.get_concept(code, release=release)
        if raw.get("code") != code:
            raise EVSResponseError("EVS returned a concept other than the one requested")
    except UpstreamUnavailableError as exc:
        if not cached:
            raise
        emit(
            logger,
            logging.WARNING,
            "lookup_cache_fallback",
            code=code,
            errorType=type(exc).__name__,
        )
        result = cached.to_dict(None, include_raw=include_raw)
        # Fixed wording: upstream text would reach the client verbatim.
        result["fallback"] = {
            "reason": "upstream_unavailable",
            "message": f"Live EVS failed ({type(exc).__name__}); this is the cached copy.",
        }
        return result

    concept = normalize_concept(raw, release_date=release.date, source="live_evs")
    uri = _concept_uri(context, concept.code, release.pinned_terminology)
    return concept.to_dict(uri, include_raw=include_raw)


def traverse(
    context: Context,
    start_codes: list[str],
    direction: Direction = "out",
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    max_edges: int = DEFAULT_MAX_EDGES,
    include_hierarchy: bool = True,
    include_roles: bool = True,
    include_associations: bool = True,
    relationship_names: list[str] | None = None,
    edge_types: list[EdgeType] | None = None,
    budget_per_kind: int | None = None,
) -> dict[str, Any]:
    """Walk NCIt relationships breadth-first from the start codes, in live EVS.

    `direction` `out` follows `child`, `role` and `association` edges, `in`
    follows `parent`, `inverse_role` and `inverse_association` edges, and
    `both` follows all six. The include flags switch hierarchy, role and
    association edges off. `edge_types` narrows the walk to the listed
    types; naming a type that the direction or the include flags exclude
    is an `invalid_request`. It is also the only way to get `descendant`
    edges (direction `out` or `both`, hierarchy included), which link each
    start code directly to every descendant that EVS places within
    `max_depth` levels. EVS gives a descendant one level, which can be
    deeper than its shortest path, so `descendant` edges can miss concepts
    that a `child` walk of the same depth reaches: up to a few percent at
    depth 2, and up to a third at depth 3 or 4, depending on the concept.
    Use `child` edges when every concept within `max_depth` is needed.
    `relationship_names` filters role and association edges by name, ignoring
    case, for example `Disease_Has_Finding`. Hierarchy edges remain included
    and carry no invented relationship name.

    Limits are clamped to depth 4, 1,000 nodes and 5,000 edges, and the
    result reports the effective `max_depth`, `max_nodes` and `max_edges`.
    `budget_per_kind` optionally limits new nodes per relationship kind,
    clamped to 1,000. Kinds take turns across the whole frontier at each
    depth; starts count against the global node limit, and edges to
    existing nodes spend no kind allowance. Mixed-kind truncation includes
    `perKind` records. A traversal shares 200 HTTP attempts across release
    discovery, retries and split batches. Exhaustion before any graph is
    available returns `bound_exceeded`; otherwise it returns a partial graph
    with `requests` truncation unless an earlier bound already dropped something.
    An exhausted kind uses `kind_budget`. Unread kinds report a lower-bound
    omitted count of zero with `exact: false` when their relation count is unknown.
    Nearer nodes claim the limits before farther ones. `truncation` is
    `{occurred: false}` unless something was dropped. It then names the
    first `bound` that still omits something: `depth`, `nodes`, `edges`, `kind_budget`,
    `requests`, or `upstream_cap`, when the relations or descendants of a concept
    were too large for the EVS response limit to read, which raising the
    node and edge limits does not help (for descendants, a smaller
    `max_depth` can). `limit` is that bound's value, `reached` what had
    been counted, and `omitted` a lower bound on nodes, edges or unread work
    left out; `exact` is false, since what lies beyond a dropped
    item was never read. A bounded final-frontier check of selected relation lists
    reports `depth` only when unseen targets remain, counting distinct targets
    one level further. Leaves and cycles to returned nodes are complete.
    The check spends the same request budget; an earlier bound still wins.
    A reported global node cut skips it; kinds already truncated are excluded.
    Descendant checks use final child lists. Inverse kinds never read final lists
    only to count continuation: each selected inverse kind at a nonempty frontier reports
    depth with omitted=0 and exact=false, without claiming a leaf or continuation.
    Every edge connects two nodes of the result. Every node and edge
    carries a `provenance` record: the release of the configured channel all data is read
    from, and how the item was reached: its `depth` (an edge has that of
    the node it reaches), and for any item but the start codes the
    `relationship` `{kind, code?, name?}` (a role or association has a
    name and a code when upstream supplies one, a hierarchy link only its kind),
    the `direction` in which that edge type is followed and the `polarity`,
    `negative` for configured NCIt exclusion roles by code (R135 to R142 by
    default). A start code that release does not contain returns `not_found`."""
    validate_kind_budget(budget_per_kind)
    start_codes, normalized_direction, selected_types, relationship_names = validate_traversal(
        start_codes,
        direction,
        max_depth,
        max_nodes,
        max_edges,
        edge_types,
        relationship_names,
    )
    selected = select_edge_types(
        normalized_direction, include_hierarchy, include_roles, include_associations, selected_types
    )
    budget = Budget(depth=max_depth, nodes=max_nodes, edges=max_edges, per_kind=budget_per_kind)
    with budgeted(budget):
        return traverse_ncit(
            context.evs,
            start_codes,
            _release(context),
            selected,
            budget,
            exclusions=exclusion_codes(context.settings, "ncit"),
            relationship_names=relationship_names,
        ).to_dict()


def evaluate(context: Context, build_id: str | None = None) -> dict[str, Any]:
    """Score the versioned queries on a selected or active NCIt build; gate production only.

    A production build that does not pass is an error; `index-builds` has its report.
    """
    return indexing.evaluation_result(context, build_id)


def concept_resource(context: Context, release: str, code: str) -> dict[str, Any]:
    """One NCIt concept pinned to release, with all get_concept content sections."""
    return get_concept(context, "ncit", code, release, include=list(get_args(ConceptInclude)))


def release_resource(context: Context, version: str) -> dict[str, Any]:
    """One served NCIt version with its upstream channel, date, alternatives and provenance."""
    rows = context.evs.get_terminologies()
    selected = served_evs_release(rows, "ncit", version, context.settings.release_channel).to_dict()
    return selected | {
        "alternatives": _alternatives(rows, selected),
        "provenance": _release_provenance(context, selected),
    }


def index_resource(context: Context, release: str) -> dict[str, Any]:
    """The active NCIt index manifest, only when it holds the requested release."""
    active = context.index.get_active_manifest()
    if active is None:
        raise PlatformError(
            "capability_unavailable",
            "No active NCIt index is available. Run index-build and index-activate first.",
            capability="NCIt index",
        )
    if active.release_version != release:
        raise index_release_error(release, active.release_version)
    return active.to_result()
