"""NCI EVS REST client and normalization logic."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from .bounds import MAX_REPLAYABLE_ATTEMPTS
from .http_client import (
    HttpClient,
    UpstreamRejectedError,
)
from .models import NcitConcept, attribution_of, utc_now_iso
from .request_policy import (
    LICENSE_KEY_HEADER as LICENSE_KEY_HEADER,  # noqa: PLC0414 - public export.
)
from .validation import (
    RelationshipKind,
    release_value,
    search_target_parameter,
    validate_text_target,
)

if TYPE_CHECKING:
    from .api_starts import ApiStarts
    from .release import ReleaseContext

SOURCE_VOCABULARIES = {"ncit": "NCI Thesaurus"}

# What a concept request asks EVS to include: enough to build the search text
# for indexing, and additionally every relation list for a lookup.
INDEX_INCLUDE = "summary,definitions,synonyms,properties"
LOOKUP_INCLUDE = (
    f"{INDEX_INCLUDE},parents,children,roles,inverseRoles,associations,inverseAssociations"
)


TERMINOLOGIES_PATH = "/api/v1/metadata/terminologies"
MAPSETS_PATH = "/api/v1/mapset"
MAPSETS_PARAMS = {"include": "minimal"}


def mapset_path(code: str) -> str:
    return f"{MAPSETS_PATH}/{quote(code, safe='')}"


def catalogue_path(terminology: str, kind: RelationshipKind) -> str:
    return f"/api/v1/metadata/{quote(terminology, safe='')}/{kind}s"


def replacements_path(terminology: str, code: str) -> str:
    return f"/api/v1/history/{quote(terminology, safe='')}/{quote(code, safe='')}/replacements"


def concept_path(terminology: str, code: str = "") -> str:
    """The path of a concept in `terminology`, or of the terminology's concept list."""

    return f"/api/v1/concept/{quote(terminology, safe='')}" + (
        f"/{quote(code, safe='')}" if code else ""
    )


def concept_batch_target(
    terminology: str, codes: Iterable[str], include: str
) -> tuple[str, dict[str, str]]:
    return concept_path(terminology), {"list": ",".join(codes), "include": include}


def descendants_target(terminology: str, code: str, max_level: int) -> tuple[str, dict[str, int]]:
    return f"{concept_path(terminology, code)}/descendants", {"maxLevel": max_level}


def search_request(
    terminology: str,
    query: str | None,
    mode: str,
    offset: int,
    limit: int,
    status: str | None = None,
    *,
    property: str | None = None,
    property_value: str | None = None,
    subset: str | None = None,
) -> tuple[str, dict[str, object]]:
    """Share the search path and parameters between admission and the actual request."""
    params: dict[str, object] = {
        "type": "contains" if mode == "lexical" else "startsWith",
        "include": "minimal,highlights",
        "fromRecord": offset,
        "pageSize": limit,
    }
    if query is not None:
        # Retain the existing parameter order for ordinary searches.
        params = {"term": query} | params
    if status is not None:
        params["conceptStatus"] = status
    for name, value in (("property", property), ("value", property_value), ("subset", subset)):
        if value is not None:
            params[name] = value
    return concept_path(terminology) + "/search", params


class EVSError(RuntimeError):
    """Base error for EVS client failures; `details` is what the error record carries."""

    def __init__(self, message: str, /, **details: Any) -> None:
        super().__init__(message)
        self.details = details


class EVSNotFoundError(EVSError):
    """The requested concept does not exist in the release that was asked for."""


class EVSResponseError(EVSError):
    """EVS returned unusable content or lacks an endpoint that must exist."""


class EVSMapsNotFoundError(EVSResponseError):
    """EVS answered 404 for a concept's maps: it does not know the code or serves no maps for it."""


class EVSReleaseMismatchError(EVSResponseError):
    """EVS served content of another release than the one requested."""


class EVSReleaseNotFoundError(EVSError):
    """EVS does not serve the release (terminology version) a request was pinned to."""


def _object(data: Any, what: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise EVSResponseError(f"EVS {what} was not an object")
    return data


def _object_list(data: Any, what: str) -> list[dict[str, Any]]:
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise EVSResponseError(f"EVS {what} was not a list of objects")
    return data


def object_list(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Return the list of objects under `key` of an EVS payload; absent or null means empty."""

    value = payload.get(key)
    return _object_list([] if value is None else value, f"field '{key}'")


def concepts_by_code(
    rows: list[dict[str, Any]], requested: Collection[str]
) -> dict[str, dict[str, Any]]:
    """The rows of a batch reply by code; each must be one requested concept, sent once."""

    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        code = row.get("code")
        if not isinstance(code, str) or code not in requested or code in found:
            raise EVSResponseError(
                "EVS returned a missing, unsolicited or duplicate batch identity"
            )
        found[code] = row
    return found


def _validate_search_page(rows: list[dict[str, Any]], total: int, offset: int, limit: int) -> None:
    if len(rows) != min(limit, max(0, total - offset)):
        raise EVSResponseError("EVS search page is incomplete or exceeds its declared total")
    seen: set[str] = set()
    for row in rows:
        code = row.get("code")
        if not isinstance(code, str) or not code or code in seen:
            raise EVSResponseError("EVS search page has a missing or duplicate concept code")
        seen.add(code)


def _verify_mapset_page(
    rows: list[dict[str, object]], code: str, offset: int, limit: int, total: int | None
) -> None:
    if len(rows) > limit or (total is not None and len(rows) != min(limit, max(0, total - offset))):
        raise EVSResponseError("EVS mapset page is incomplete or exceeds its reported window")
    if any("mapsetCode" in row and row["mapsetCode"] != code for row in rows):
        raise EVSResponseError("EVS page contains entries for a different mapset")


def _mapset_total(page: dict[str, object], window: dict[str, int]) -> int | None:
    echo = page.get("parameters", window)
    if not _matches_mapset_window(echo, window):
        raise EVSResponseError("EVS mapset page describes a different window")
    if "total" not in page:
        return None
    total = page["total"]
    if type(total) is not int or total < 0:
        raise EVSResponseError("EVS mapset page has a malformed total")
    return total


def _matches_mapset_window(echo: object, window: dict[str, int]) -> bool:
    return isinstance(echo, dict) and all(
        type(echo.get(key)) is int and echo[key] == value for key, value in window.items()
    )


def _validate_search_start(parameters: object, offset: int) -> None:
    if isinstance(parameters, dict) and parameters.get("fromRecord", offset) != offset:
        raise EVSResponseError("EVS search page starts at a different record")


def _validate_search_release(
    parameters: object, release: ReleaseContext, redact: Callable[[str], str]
) -> None:
    """A page without rows names its release only here; one it reports must be the pin."""

    reported = parameters.get("terminology") if isinstance(parameters, dict) else None
    if reported in (None, [release.pinned_terminology]):
        return
    prefix = f"{release.terminology}_"
    match reported:
        case [str(name)] if name.startswith(prefix):
            served = {"version": name.removeprefix(prefix)}
            verify_release([served], release.version, redact=redact)
        case _:
            raise EVSResponseError("EVS search page describes a different terminology")


def _validate_search_filters(parameters: object, sent: dict[str, object]) -> None:
    expected = {
        key: value if key == "value" else [value]
        for key, value in sent.items()
        if key in ("property", "value", "subset", "conceptStatus")
    }
    if expected:
        reported = _object(parameters, "search parameters")
        if any(reported.get(key) != value for key, value in expected.items()):
            raise EVSResponseError("EVS search did not report the requested filters")


def _empty_terminologies(data: Any) -> str | None:
    return "EVS listed no terminologies" if data == [] else None


def verify_release(
    concepts: Iterable[Mapping[str, object]],
    release_version: str,
    *,
    redact: Callable[[str], str],
) -> None:
    """Fail unless every concept payload was served from the release that was requested."""

    served, unavailable, withheld = _served_releases(concepts, release_version, redact)
    if not unavailable and served <= {release_version}:
        return
    details: dict[str, object] = {"requested": release_version, "source": "evs"}
    if served:
        details["served"] = sorted(served)
    if withheld:
        details["withheld"] = ["served"]
    message = (
        "Served release data is unavailable. Use resolve_release for the "
        "current release, not the release of the failed response."
        if unavailable
        else "EVS served content of another release than the one requested"
    )
    raise EVSReleaseMismatchError(message, **details)


def is_inward_map(row: Mapping[str, object], code: str, terminology: str) -> bool:
    """Whether a concept of another terminology maps to this one, so that the map is not its own.

    A source of this terminology and a target labelled GDC exclude that. Such a row stays with
    the others, and `verify_maps` refuses it when it names another concept.
    """

    named = row.get("source")
    ours = (
        str(named).casefold() == terminology.casefold()
        if named not in (None, "")
        else row.get("sourceCode") in (None, "", code)
    )
    return (
        not ours
        and row.get("targetTerminology") != "GDC"
        and bool(row.get("targetCode"))
        and _is_side(row, "target", code, terminology)
    )


def verify_maps(
    rows: Iterable[Mapping[str, object]],
    code: str,
    terminology: str,
    release_version: str,
    redact: Callable[[str], str],
) -> None:
    """A map may omit its source; one it names must be the requested concept and release."""

    for row in rows:
        if not _is_side(row, "source", code, terminology):
            raise EVSResponseError("EVS returned a map from a concept other than the one requested")
        version = row.get("sourceTerminologyVersion")
        if version not in (None, ""):
            verify_release([{"version": version}], release_version, redact=redact)


def _is_side(row: Mapping[str, object], side: str, code: str, terminology: str) -> bool:
    """Whether this side of a map is the concept, as far as the row names it.

    `source` and `target` hold the short name of the terminology, in the case the mapset uses
    (EVS sends `ncit`, but also `GDC`). `sourceTerminology` is a label that EVS spells in two ways.
    """

    named = row.get(side)
    return row.get(f"{side}Code") in (None, "", code) and (
        named in (None, "") or str(named).casefold() == terminology.casefold()
    )


def _served_releases(
    concepts: Iterable[Mapping[str, object]], requested: str, redact: Callable[[str], str]
) -> tuple[set[str], bool, bool]:
    served: set[str] = set()
    unavailable = withheld = False
    for raw in concepts:
        value = raw.get("version")
        if value == requested:
            served.add(requested)
            continue
        version = release_value(value)
        if version is None or redact(version) != version:
            unavailable = True
            withheld |= "version" in raw
        else:
            served.add(version)
    return served, unavailable, withheld


def verify_content(
    concepts: list[dict[str, Any]],
    release: ReleaseContext,
    *,
    redact: Callable[[str], str],
) -> None:
    """Check self-described concept content against the call's pinned identity."""

    verify_release(concepts, release.version, redact=redact)
    if any(raw.get("terminology") != release.terminology for raw in concepts):
        raise EVSResponseError("EVS returned content of another or missing terminology")


def _property_values(properties: list[dict[str, Any]], kind: str) -> list[Any]:
    return [
        item.get("value") for item in properties if item.get("type") == kind and item.get("value")
    ]


def _sent(item: Mapping[str, object], keys: Mapping[str, str]) -> dict[str, object]:
    """Rename the fields EVS sent; one it omitted stays absent, an explicit null stays null."""

    return {name: item[key] for name, key in keys.items() if key in item}


def _evidence(raw: dict[str, Any]) -> dict[str, Any]:
    """The definitions, synonyms and classifying properties of a concept payload."""

    properties = object_list(raw, "properties")
    return {
        "definitions": [
            _sent(item, {"definition": "definition", "type": "type", "source": "source"})
            for item in object_list(raw, "definitions")
            if item.get("definition")
        ],
        "synonyms": [
            _sent(
                item, {"name": "name", "term_type": "termType", "type": "type", "source": "source"}
            )
            for item in object_list(raw, "synonyms")
            if item.get("name")
        ],
        "semantic_types": _property_values(properties, "Semantic_Type"),
        "contributing_sources": _property_values(properties, "Contributing_Source"),
    }


def _required_text(raw: Mapping[str, object], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise EVSResponseError(f"EVS returned a concept without a usable {key}")
    return value


def verify_concept_flags(raw: Mapping[str, object]) -> None:
    if not isinstance(raw.get("active"), bool):
        raise EVSResponseError("EVS returned a concept without its boolean active status")
    if raw.get("leaf") is not None and not isinstance(raw["leaf"], bool):
        raise EVSResponseError("EVS returned a concept whose leaf flag is not a boolean")


def normalize_concept(
    raw: dict[str, Any],
    release_date: str | None,
    source: str,
    retrieved_at: str | None = None,
) -> NcitConcept:
    # verify_content has already matched terminology and version with the call's release.
    terminology: str = raw["terminology"]
    return NcitConcept(
        code=_required_text(raw, "code"),
        preferred_name=_required_text(raw, "name"),
        # Any other terminology keeps its identifier as the label.
        source_vocabulary=SOURCE_VOCABULARIES.get(terminology, terminology),
        terminology=terminology,
        release_version=raw["version"],
        release_date=release_date,
        retrieved_at=retrieved_at or utc_now_iso(),
        source=source,
        evidence=_evidence(raw),
        raw=raw,
    )


# What EVS says of a request pinned to a release it does not serve.
_UNKNOWN_TERMINOLOGY = re.compile(r"Terminology not found\s*=\s*([A-Za-z0-9._-]{1,64})(?=[\s)]|$)")


class EVSClient:
    """Read-only EVS REST client.

    Every content method requires a ReleaseContext and addresses that release.
    Full concept payloads must describe the same terminology and version.
    """

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 30.0,
        *,
        user_agent: str,
        max_attempts: int = MAX_REPLAYABLE_ATTEMPTS,
        retry_backoff_seconds: float = 0.25,
        max_response_bytes: int = 10 * 1024 * 1024,
        license_key: str | None = None,
        starts: ApiStarts | None = None,
    ) -> None:
        self.http = HttpClient(
            base_url,
            label="EVS",
            starts=starts,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
            max_response_bytes=max_response_bytes,
            size_bound="NCI_SIP_EVS_MAX_RESPONSE_BYTES",
            credentials={LICENSE_KEY_HEADER: license_key} if license_key else None,
            user_agent=user_agent,
        )

    @property
    def max_response_bytes(self) -> int:
        return self.http.max_response_bytes

    def uri(self, path: str, params: dict[str, Any] | None = None) -> str:
        """The URL of `path`: what a request for it asks, for an item's provenance."""

        return self.http.url(path, params)

    def get_gdc_mapset(self, release: ReleaseContext) -> dict[str, Any]:
        """Read the unpinned mapset and verify its self-described release."""
        data = self._get_existing("/api/v1/mapset/NCIt_Maps_To_GDC")
        if not isinstance(data, dict) or data.get("code") != "NCIt_Maps_To_GDC":
            raise EVSResponseError("EVS returned a malformed GDC mapset identity")
        verify_release([data], release.version, redact=self.http._redact)
        return data

    def get_mapsets(self) -> list[dict[str, object]]:
        """Read the whole EVS catalogue without selecting a terminology release."""

        # A catalogue 404 is an upstream refusal, not evidence that a release was withdrawn.
        return _object_list(self.http.get_json(MAPSETS_PATH, MAPSETS_PARAMS), "mapset catalogue")

    def get_mapset_detail(self, path: str) -> dict[str, object]:
        """An unpinned mapset's identity record, without classifying refusals as releases."""
        return _object(self.http.get_json(path), "mapset detail")

    def get_mapset_entries(
        self, path: str, code: str, offset: int, limit: int
    ) -> tuple[list[dict[str, object]], int | None, str | None]:
        """Read an atomic, unfiltered mapset page, preserving EVS's reported total."""
        window = {"fromRecord": offset, "pageSize": limit}
        page = _object(self.http.get_json(path, window), "mapset page")
        total = _mapset_total(page, window)
        rows = object_list(page, "maps")
        _verify_mapset_page(rows, code, offset, limit, total)
        if page.get("maps") is None and total is None:
            raise EVSResponseError("EVS omitted mapset entries without an exhaustion total")
        return rows, total, attribution_of(page, "evs")

    def get_gdc_maps(self, code: str, release: ReleaseContext) -> list[dict[str, Any]]:
        """Read the exact pinned concept's map array; the seam selects GDC target rows."""
        path = concept_path(release.pinned_terminology, code) + "/maps"
        try:
            rows = self._get_json(path)
        except EVSNotFoundError as exc:
            # The mapset was just read from the same base URL, so the address is not in doubt.
            # A code can contain the configured key, which the path in `exc` no longer shows.
            message = (
                f"{exc}; EVS has no concept {code} in {release.pinned_terminology}, "
                "or no maps for it"
            )
            raise EVSMapsNotFoundError(self.http._redact(message), **exc.details) from exc
        return _object_list(rows, "concept maps")

    def _get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        reject: Callable[[Any], str | None] | None = None,
    ) -> Any:
        """GET a JSON document; HTTP 404 raises EVSNotFoundError.

        That means "no such concept" only for a single-concept request; the other methods go
        through `_get_existing`.
        """

        try:
            return self.http.get_json(path, params, reject=reject)
        except UpstreamRejectedError as exc:
            if exc.details.get("status") != HTTPStatus.NOT_FOUND:
                raise
            unknown = _UNKNOWN_TERMINOLOGY.search(exc.body_message)
            if unknown:
                raise EVSReleaseNotFoundError(str(exc), requested=unknown[1], source="evs") from exc
            # The shared client already replaced an echoed credential; preserve release
            # classification without interpreting any other upstream-controlled token.
            if re.search(r"Terminology not found\s*=\s*\[redacted\](?=[\s)]|$)", exc.body_message):
                raise EVSReleaseNotFoundError(
                    str(exc), requested="[redacted]", source="evs"
                ) from exc
            raise EVSNotFoundError(str(exc), **exc.details) from exc

    def _get_existing(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        reject: Callable[[Any], str | None] | None = None,
    ) -> Any:
        """GET a document that must exist, so a 404 means a wrong endpoint or release."""

        try:
            return self._get_json(path, params, reject=reject)
        except EVSNotFoundError as exc:
            raise EVSResponseError(
                f"{exc}; EVS does not serve this endpoint or release, check NCI_SIP_EVS_BASE_URL",
                **exc.details,
            ) from exc

    def get_api_version(self) -> dict[str, Any]:
        return _object(self._get_existing("/api/v1/version"), "version response")

    def get_terminologies(
        self, terminology: str | None = None, *, latest: bool = False, tag: str | None = None
    ) -> list[dict[str, Any]]:
        """The terminology rows EVS lists; `latest` and `tag` select a channel's current release."""

        params = {"terminology": terminology, "latest": "true" if latest else None, "tag": tag}
        reject = None
        if terminology is None and not latest and tag is None:
            # Unfiltered EVS metadata must name at least one served terminology.
            reject = _empty_terminologies
        return _object_list(
            self._get_existing(TERMINOLOGIES_PATH, params, reject=reject),
            "terminology metadata",
        )

    def get_concepts_by_codes(
        self,
        codes: Iterable[str],
        release: ReleaseContext,
        include: str = INDEX_INCLUDE,
    ) -> list[dict[str, Any]]:
        """Fetch several concepts in one request; EVS omits codes it does not know."""

        code_list = list(codes)
        if not code_list:
            return []
        data = self._get_existing(
            *concept_batch_target(release.pinned_terminology, code_list, include)
        )
        concepts = _object_list(data, "concept list response")
        verify_content(concepts, release, redact=self.http._redact)
        for raw in concepts:
            if "children" in include.split(","):
                _verify_children(raw)
            for key in ("parents", "children"):
                _verify_supplied(object_list(raw, key), release, redact=self.http._redact)
        return concepts

    def get_relationship_catalogue(
        self, release: ReleaseContext, kind: RelationshipKind
    ) -> list[dict[str, Any]]:
        """Read one release's roles or associations, verifying every row's identity."""

        rows = _object_list(
            self._get_existing(catalogue_path(release.pinned_terminology, kind)),
            f"{kind} catalogue",
        )
        verify_content(rows, release, redact=self.http._redact)
        return rows

    def get_index_page(
        self, release: ReleaseContext, offset: int
    ) -> tuple[int, list[dict[str, Any]]]:
        """Read an unfiltered, pinned search page for an operator's full index build."""
        data = _object(
            self._get_existing(
                concept_path(release.pinned_terminology) + "/search",
                {"include": INDEX_INCLUDE, "pageSize": 1000, "fromRecord": offset},
            ),
            "index search page",
        )
        total = data.get("total")
        if type(total) is not int or total < 1:
            raise EVSResponseError("EVS index search page has no positive integer total")
        concepts = _object_list(data.get("concepts"), "index search concepts")
        verify_content(concepts, release, redact=self.http._redact)
        return total, concepts

    def search_concepts(
        self,
        release: ReleaseContext,
        query: str | None,
        mode: str,
        offset: int,
        limit: int,
        status: str | None = None,
        *,
        property: str | None = None,
        property_value: str | None = None,
        subset: str | None = None,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Preserve the pinned page after checking its total and reported filters."""
        path, params = search_request(
            release.pinned_terminology,
            query,
            mode,
            offset,
            limit,
            status,
            property=property,
            property_value=property_value,
            subset=subset,
        )
        validate_text_target(self.uri(path, params), search_target_parameter(query))
        data = _object(
            self._get_existing(path, params),
            "search page",
        )
        total = data.get("total")
        if type(total) is not int or total < 0:
            raise EVSResponseError("EVS search page has no nonnegative integer total")
        # EVS omits concepts entirely when total is zero; a positive total still
        # fails the completeness check below if its page is missing.
        rows = object_list(data, "concepts")
        _validate_search_page(rows, total, offset, limit)
        verify_content(rows, release, redact=self.http._redact)
        _validate_search_release(data.get("parameters"), release, self.http._redact)
        _validate_search_start(data.get("parameters"), offset)
        _validate_search_filters(data.get("parameters"), params)
        return total, rows

    def get_properties(self, release: ReleaseContext) -> list[tuple[str, str]]:
        """Read the release's own property codes/names without retaining a catalogue."""
        rows = _object_list(
            self._get_existing(
                f"/api/v1/metadata/{quote(release.pinned_terminology, safe='')}/properties",
                {"include": "minimal"},
            ),
            "property catalogue",
        )
        if not rows:
            raise EVSResponseError("EVS returned an empty property catalogue")
        for row in rows:
            for field in ("code", "name"):
                if not isinstance(row.get(field), str) or not row[field]:
                    raise EVSResponseError("EVS returned a property catalogue without codes/names")
        verify_content(rows, release, redact=self.http._redact)
        return [(row["code"], row["name"]) for row in rows]

    def get_concept(
        self,
        code: str,
        release: ReleaseContext,
        include: str = LOOKUP_INCLUDE,
    ) -> dict[str, Any]:
        try:
            data = self._get_json(
                concept_path(release.pinned_terminology, code), {"include": include}
            )
        except EVSNotFoundError as exc:
            raise EVSNotFoundError(str(exc), identifiers=[code]) from exc
        concept = _object(data, "concept response")
        verify_content([concept], release, redact=self.http._redact)
        return concept

    def get_descendants(
        self, code: str, max_level: int, release: ReleaseContext
    ) -> list[dict[str, Any]]:
        """Fetch the descendants EVS places within `max_level` levels, each with its `level`.

        The concept must be known to exist: a 404 here is not reported as a
        missing concept. Compact entries need not self-describe their release: the
        pinned path establishes it, but an identity they do supply must agree with it.
        """

        data = self._get_existing(*descendants_target(release.pinned_terminology, code, max_level))
        rows = _object_list(data, "descendants response")
        _verify_supplied(rows, release, redact=self.http._redact)
        return rows

    def get_replacements(self, code: str, release: ReleaseContext) -> list[dict[str, Any]]:
        """Read one verified concept's compact replacement history in the pinned release.

        A history 404 is an upstream failure, not an empty history. Rows need not
        self-describe their release, but any supplied identity must agree with the pin.
        """
        rows = _object_list(
            self._get_existing(replacements_path(release.pinned_terminology, code)),
            "replacement history",
        )
        for row in rows:
            _verify_history_row(row, code, release, redact=self.http._redact)
        return rows

    def get_paths_to_root(self, code: str, release: ReleaseContext) -> list[list[dict[str, Any]]]:
        """Every platform path, in its order; the caller has verified the seed exists."""
        data = self._get_existing(
            concept_path(release.pinned_terminology, code) + "/pathsToRoot",
            {"include": "minimal"},
        )
        if not isinstance(data, list):
            raise EVSResponseError("EVS pathsToRoot was not a list")
        paths = [_object_list(path, "path to root") for path in data]
        for path in paths:
            _verify_path(path, code, release, redact=self.http._redact)
        return paths


def _verify_path(
    path: list[dict[str, Any]],
    code: str,
    release: ReleaseContext,
    *,
    redact: Callable[[str], str],
) -> None:
    codes = [raw.get("code") for raw in path]
    if codes[:1] != [code]:
        raise EVSResponseError("EVS returned a path that does not start with the requested concept")
    if not all(isinstance(value, str) and value for value in codes):
        raise EVSResponseError("EVS returned a path without concept codes")
    if len(set(codes)) != len(codes):
        raise EVSResponseError("EVS returned a cyclic path to root")
    verify_content(path, release, redact=redact)


def _verify_history_row(
    row: dict[str, Any],
    code: str,
    release: ReleaseContext,
    *,
    redact: Callable[[str], str],
) -> None:
    if row.get("code") != code:
        raise EVSResponseError(
            "EVS returned replacement history for another or missing source code"
        )
    _verify_supplied([row], release, redact=redact)


def _verify_children(raw: dict[str, object]) -> None:
    """EVS omits an empty list, so only the leaf flag tells no children from children not sent."""
    if raw.get("leaf") is False and not object_list(raw, "children"):
        raise EVSResponseError("EVS says a concept has children but sent none")


def _verify_supplied(
    rows: Sequence[Mapping[str, object]], release: ReleaseContext, *, redact: Callable[[str], str]
) -> None:
    """Compact rows may omit their identity; one they supply must agree with the pin.

    Reading a linked concept later proves that the concept exists, not that this release links it.
    """
    verify_release([row for row in rows if "version" in row], release.version, redact=redact)
    if any(row.get("terminology", release.terminology) != release.terminology for row in rows):
        raise EVSResponseError("EVS returned a row of another terminology")
