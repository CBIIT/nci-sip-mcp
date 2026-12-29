"""Contract-backed caDSR operations; no local substitute for upstream content."""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from functools import partial
from html.parser import HTMLParser
from http import HTTPStatus
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from .api_starts import ApiStarts
from .audit import secrets
from .bounds import MAX_REPLAYABLE_ATTEMPTS
from .config import CADSR_STAGING_ORIGIN, Settings
from .errors import PlatformError
from .http_client import HttpClient
from .release import RegistryMetadataError, RegistryState, registry_state
from .upstream import decode_upstream_json
from .validation import (
    ITEM_VERSION_FORM,
    REGISTRY_ID_FORM,
    validate_identifier,
    validate_text_target,
)

# More digits are no number of matches, and Python refuses to read thousands of them.
_MAX_COUNT_DIGITS = 18
DATA_API = "/NCIAPI/1.0/api"
FORM_API = "/NCIFormAPI.v2_0:NciFormApiRad"
CONTEXT_NAMES = "/NCILovAPI/1.0/api/v1/context_names"
CDE_MATCH = "/NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch"
VM_MATCH = "/vmMatch/v1/vmMatch"
EXPORT_FOLDER = "/CDE/XML/"
DISTRIBUTION = "releasedCDEsXML-OD.zip"
_LISTING_DATE = re.compile(r"(?<!\S)\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?!\S)")

# caDSR GETs may retry once. The shared client does not replay the matching POSTs.
CADSR_MAX_ATTEMPTS = MAX_REPLAYABLE_ATTEMPTS
# Space retries to avoid immediate repeat load; the delay is unmeasured. Re-measure
# caDSR recovery times and retry traffic before changing it.
CADSR_RETRY_BACKOFF_SECONDS = 0.25
# Bound response memory; the limit is unmeasured. Re-measure caDSR response sizes
# and memory use before changing it.
CADSR_MAX_RESPONSE_BYTES = 10 * 1024 * 1024


def _form_absence(public_id: str, payload: bytes, status: int | None) -> None:
    if status != HTTPStatus.OK:
        return
    try:
        data = decode_upstream_json(payload)
    except ValueError, RecursionError:
        # ValueError: bad JSON, bad UTF-8 or an integer over the configured digit limit; the
        # common parser reports malformed JSON and HTML.
        return
    if _empty_error_form(data):
        # recorded/cadsr/form-unknown.json supplies no machine-readable absence code.
        # A genuine platform failure in exactly this shape would also read as not found.
        raise PlatformError(
            "not_found",
            "No form has that public id and version. Check the identifier or version.",
            identifiers=[public_id],
        )


def _empty_error_form(data: Any) -> bool:
    if not isinstance(data, dict) or "form" not in data or data["form"] is not None:
        return False
    envelope = data.get("apiResponse")
    return isinstance(envelope, dict) and envelope.get("type") == "E"


def _unusable(problem: str) -> PlatformError:
    message = f"caDSR {problem}. Ask the operator to check the API."
    return PlatformError("upstream_unavailable", message, surface="cadsr")


class CountDifference(NamedTuple):
    """The number of matches caDSR announced and the number of rows it sent."""

    announced: int
    received: int


def _announced(group: Mapping[str, object]) -> int | None:
    value = group.get("numberOfMatches")
    if value is None:
        return None
    digits = str(value)
    if not digits.isdecimal() or len(digits.lstrip("0")) > _MAX_COUNT_DIGITS:
        raise _unusable("returned malformed numberOfMatches")
    return int(digits.lstrip("0") or 0)


def count_difference(
    group: Mapping[str, object], received: int, limit: int | None = None
) -> CountDifference | None:
    """How the rows differ from the announced number; the limit we sent explains fewer rows.

    What caDSR counts is an open question (docs/upstream/cadsr.md), so rows are never refused.
    """
    announced = _announced(group)
    if announced is None:
        return None
    if announced and not received:
        raise _unusable(f"announced numberOfMatches {announced:,} but sent no match")
    asked = announced if limit is None else min(announced, limit)
    return CountDifference(announced, received) if not asked <= received <= announced else None


def _require_matches(group: Mapping[str, object], envelope: object) -> None:
    """Refuse a value-match group without a list; caDSR omits the list only for no match."""
    if group.get("matches") is not None:
        return
    success = isinstance(envelope, dict) and envelope.get("type") == "S"
    if "matches" in group or group.get("numberOfMatches") != "0" or not success:
        count_difference(group, 0)
        raise _unusable("returned malformed matches")


class _ExportListing(HTMLParser):
    """Read logical rows in Apache preformatted and table directory listings."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[str] = []
        self.text: list[str] = []
        self.links = 0
        self.in_row = False

    def finish_row(self) -> None:
        self.rows.extend([" ".join(self.text)] * self.links)
        self.text = []
        self.links = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.finish_row()
            self.in_row = True
        if tag == "br" and not self.in_row:
            self.finish_row()
        if tag == "a" and dict(attrs).get("href") == DISTRIBUTION:
            self.links += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "tr":
            self.finish_row()
            self.in_row = False

    def handle_data(self, data: str) -> None:
        if self.in_row:
            self.text.append(data)
            return
        parts = data.split("\n")
        self.text.append(parts[0])
        for part in parts[1:]:
            self.finish_row()
            self.text.append(part)


def export_state(listing: str) -> RegistryState:
    parser = _ExportListing()
    parser.feed(listing)
    parser.close()
    parser.finish_row()
    if len(parser.rows) != 1:
        raise RegistryMetadataError("The caDSR export listing must name one distribution row")
    dates = _LISTING_DATE.findall(parser.rows[0])
    if len(dates) != 1:
        raise RegistryMetadataError("The caDSR export distribution has no unambiguous date")
    date, time = dates[0].split()
    return registry_state(f"{date}T{time}", source_distribution=DISTRIBUTION)


def _payload(response: Any, key: str) -> Any:
    if not isinstance(response, dict) or key not in response:
        raise PlatformError(
            "upstream_unavailable",
            "caDSR returned an incomplete response. Retry later.",
            surface="cadsr",
        )
    return response[key]


def _items(response: Any, key: str, item_type: type = dict) -> list[Any]:
    value = _payload(response, key)
    if not isinstance(value, list) or any(not isinstance(item, item_type) for item in value):
        raise PlatformError(
            "upstream_unavailable",
            "caDSR returned a malformed list. Retry later.",
            surface="cadsr",
        )
    return value


def _item(response: Any, key: str) -> dict[str, Any] | None:
    value = _payload(response, key)
    envelope = response.get("apiResponse")
    if value is None and isinstance(envelope, dict) and envelope.get("type") == "I":
        return None
    if not isinstance(value, dict):
        raise PlatformError(
            "upstream_unavailable",
            "caDSR returned a malformed item. Retry later.",
            surface="cadsr",
        )
    return value


def _version_params(version: str | None) -> dict[str, Any]:
    if version is not None:
        validate_identifier(version, ITEM_VERSION_FORM, "version")
    return {"version": version}


def data_element_request(public_id: str, version: str | None) -> tuple[str, dict[str, Any]]:
    return f"{DATA_API}/DataElement/{public_id}", _version_params(version)


def question_request(text: str) -> tuple[str, dict[str, object]]:
    """Use the same question target for admission and the upstream request."""
    return f"{DATA_API}/DataElements/ReferenceDocument", {
        "documentText": text,
        "documentType": "Preferred Question Text",
        "headerOnly": "true",
    }


def _is_staging(base_url: str) -> bool:
    """Whether `base_url` addresses the staging origin: scheme, host and effective port."""

    def origin(url: str) -> tuple[str, str | None, int | None]:
        parts = urlsplit(url)
        return parts.scheme, parts.hostname, parts.port or 443

    return origin(base_url) == origin(CADSR_STAGING_ORIGIN)


class CaDSRClient:
    def __init__(self, settings: Settings, *, user_agent: str) -> None:
        credential = settings.cadsr_credential
        headers = (
            {
                # HTTP field names are case-insensitive; urllib.request.Request normalizes
                # the name and no caller reads the original spelling. Recheck if the transport
                # or header handling changes, or if the co-located kills in #906's frozen
                # verdict (artifact 16579660200) no longer cover the generated mutations.
                "Authorization": "Basic "  # pragma: no mutate
                + base64.b64encode(credential.encode()).decode()
            }
            if credential
            else {}
        )
        hint = "check the NIH VPN for caDSR staging" if _is_staging(settings.cadsr_base_url) else ""
        transport = partial(
            HttpClient,
            label="CADSR",
            starts=ApiStarts(settings.cadsr_starts_per_second),
            max_attempts=CADSR_MAX_ATTEMPTS,
            retry_backoff_seconds=CADSR_RETRY_BACKOFF_SECONDS,
            max_response_bytes=CADSR_MAX_RESPONSE_BYTES,
            size_bound="cadsr_response_bytes",
            user_agent=user_agent,
        )
        self.http = transport(
            settings.cadsr_base_url,
            timeout_seconds=settings.timeout_seconds,
            credentials=headers,
            redact_values=secrets(None, credential),
            unresolved_hint=hint,
        )
        self.match_http = transport(
            settings.cadsr_base_url,
            timeout_seconds=settings.match_timeout_seconds,
            credentials=headers,
            redact_values=secrets(None, credential),
            unresolved_hint=hint,
        )
        self.export_http = transport(
            settings.cadsr_ftp_url,
            timeout_seconds=settings.timeout_seconds,
        )

    def get_data_element(self, public_id: str, version: str | None = None) -> dict[str, Any] | None:
        validate_identifier(public_id, REGISTRY_ID_FORM, "publicId")
        path, params = data_element_request(public_id, version)
        response = self.http.get_json(path, params)
        return _item(response, "DataElement")

    def get_by_question_text(self, text: str) -> list[dict[str, Any]]:
        path, params = question_request(text)
        validate_text_target(self.http.url(path, params), "questionText")
        response = self.http.get_json(path, params)
        return _items(response, "DataElements")

    def list_contexts(self) -> list[str]:
        response = self.http.get_json(CONTEXT_NAMES)
        return _items(response, "contextNames", str)

    def get_form(self, public_id: str, version: str | None = None) -> dict[str, Any] | None:
        validate_identifier(public_id, REGISTRY_ID_FORM, "publicId")
        response = self.http.get_json(
            f"{FORM_API}/Form/{public_id}",
            _version_params(version),
            interpret=partial(_form_absence, public_id),
        )
        return _item(response, "form")

    def get_crdc_list(self) -> list[dict[str, Any]]:
        response = self.http.get_json(f"{DATA_API}/DataElements/getCRDCList")
        return _items(response, "CRDCDataElements")

    def match_data_element(self, entity: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        """Send one contract apiinput object, with no alternative-body retry."""
        response = self.match_http.post_json(CDE_MATCH, entity, headers=headers)
        value = _item(response, "matchResults")
        if value is None:
            raise PlatformError(
                "upstream_unavailable", "caDSR omitted match results. Retry later.", surface="cadsr"
            )
        return value

    def match_value_meanings(
        self, entities: list[dict[str, str]], headers: dict[str, str]
    ) -> list[dict[str, Any]]:
        response = self.match_http.post_json(VM_MATCH, entities, headers=headers)
        groups = _items(response, "matchResults")
        envelope = response.get("apiResponse")
        for group in groups:
            # Classify omissions while the upstream envelope is still available.
            _require_matches(group, envelope)
        return groups

    def resolve_registry_release(self) -> RegistryState:
        """Read the registry's export-date state without assigning a timezone.

        The export folder gives local server time without a zone: generatedAt preserves
        its minute precision and carries no offset, never the ZIP's Last-Modified date.
        """
        return export_state(self.export_http.get_text(EXPORT_FOLDER))
