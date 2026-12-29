"""The release model: which release a call reads, resolved once and threaded through it.

A `ReleaseContext` names the EVS release every request of one call is pinned to. It is resolved
explicitly by `resolve_evs_release` for discovery. Content calls use the supplied release or
the shared selection scope's implicit NCIt pin. Discovery operations remain fresh.
Stateful handshake HTTP sessions and stdio connections retain an implicit content pin (X-22);
sessionless HTTP resolves per call, regardless of the configured session mode.
`registry_state` is the caDSR counterpart: caDSR publishes no registry release, so the state
is the export's date and never an invented identifier (A3.8).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .errors import PlatformError, with_next_step
from .results import RegistryReleaseResult, ReleaseSelectionRecord
from .validation import (
    RELEASE_CHANNELS,
    RELEASE_FORM,
    ReleaseChannel,
    validate_channel,
)

if TYPE_CHECKING:
    from .evs import EVSClient


@dataclass(frozen=True, slots=True)
class ReleaseContext:
    """One release of an EVS terminology, as one call pins its requests to it."""

    terminology: str
    channel: ReleaseChannel | None
    version: str
    date: str | None
    # The path segment that addresses exactly this release, for example `ncit_26.09d`.
    pinned_terminology: str

    def to_dict(self) -> ReleaseSelectionRecord:
        result: ReleaseSelectionRecord = {
            "terminology": self.terminology,
            "version": self.version,
            "date": self.date,
        }
        if self.channel is not None:
            result["channel"] = self.channel
        return result


CHANNEL_NEXT_STEP = (
    "Retry later, or set NCI_SIP_RELEASE_CHANNEL to the other channel (monthly or weekly)"
)
OTHER_NEXT_STEP = (
    "Name no channel, because only NCIt has them, and read list_terminologies for what EVS serves"
)


def _not_available(
    message: str,
    requested: str,
    found: list[str] | None = None,
    next_step: str = CHANNEL_NEXT_STEP,
) -> PlatformError:
    return PlatformError(
        "release_not_available",
        with_next_step(message, next_step),
        requested=requested,
        source="evs",
        **({"found": found} if found else {}),
    )


def resolve_evs_release(evs: EVSClient, terminology: str, channel: str) -> ReleaseContext:
    """The release `channel` currently names for `terminology`, or `release_not_available`.

    `latest` is set per channel, so the query asks for the rows that are both latest and
    tagged with the channel and requires exactly one. Zero or several rows mean EVS does not
    name the release, and none is guessed.
    """

    rows = evs.get_terminologies(terminology, latest=True, tag=channel)
    return select_evs_release(rows, terminology, channel)


def select_evs_release(
    rows: list[dict[str, Any]], terminology: str, channel: str
) -> ReleaseContext:
    """Verify already-fetched channel metadata without requesting the release again."""

    requested = f"{terminology} {channel}"
    row = _one_release_row(rows, requested, _next_step(terminology))
    tags = row.get("tags")
    if row.get("terminology") == terminology and (
        not isinstance(tags, dict) or tags.get(channel) != "true"
    ):
        raise _not_available(
            "EVS returned a release without the requested channel",
            channel,
            next_step=_next_step(terminology),
        )
    return _selected(row, terminology, validate_channel(channel), requested)


def current_release(
    evs: EVSClient, terminology: str, configured: str, channel: str | None = None
) -> ReleaseContext:
    """The release EVS serves now, for discovery and to replace a withdrawn cursor release.

    EVS tags only NCIt's releases with a channel. Any other terminology's is its sole latest row,
    and then no channel is reported. A channel the caller names must be tagged.
    """

    if terminology == "ncit" or channel is not None:
        return resolve_evs_release(evs, terminology, channel or configured)
    rows = evs.get_terminologies(terminology, latest=True)
    row = _one_release_row(rows, terminology, OTHER_NEXT_STEP)
    return _selected(row, terminology, None, terminology)


def _next_step(terminology: str) -> str:
    return CHANNEL_NEXT_STEP if terminology == "ncit" else OTHER_NEXT_STEP


def _selected(
    row: dict[str, Any], terminology: str, channel: ReleaseChannel | None, requested: str
) -> ReleaseContext:
    if row.get("terminology") != terminology or row.get("latest") is not True:
        raise _not_available(
            "EVS returned conflicting release identity",
            requested,
            next_step=_next_step(terminology),
        )
    version, pinned = row.get("version"), row.get("terminologyVersion")
    if not isinstance(version, str) or re.fullmatch(RELEASE_FORM, version) is None:
        raise _not_available(
            "EVS returned an invalid release version", requested, next_step=_next_step(terminology)
        )
    _verify_pinned_segment(pinned, terminology)
    return ReleaseContext(
        terminology, channel, version, row.get("date"), pinned or f"{terminology}_{version}"
    )


def _verify_pinned_segment(segment: Any, terminology: str) -> None:
    # EVS may use a path spelling different from the display version, but it must
    # still be a single release-qualified segment of the requested terminology.
    if segment is None:
        return
    if (
        not isinstance(segment, str)
        or re.fullmatch(re.escape(terminology) + "_" + RELEASE_FORM.strip("^$"), segment) is None
    ):
        raise _not_available(
            "EVS returned a conflicting pinned terminology",
            terminology,
            next_step=_next_step(terminology),
        )


def served_evs_release(
    rows: list[dict[str, Any]], terminology: str, version: str, preferred_channel: str
) -> ReleaseContext:
    """Select an explicitly requested served version, without resolving a moving alias."""
    matching = [
        row
        for row in rows
        if row.get("terminology") == terminology and row.get("version") == version
    ]
    if len(matching) != 1:
        raise _not_available(
            "EVS does not uniquely name this release",
            version,
            next_step="Read resolve_release for served versions",
        )
    row = matching[0]
    channel = _served_channel(row, version, preferred_channel)
    pinned_terminology = row.get("terminologyVersion")
    _verify_pinned_segment(pinned_terminology, terminology)
    return ReleaseContext(
        terminology,
        channel,
        version,
        row.get("date"),
        pinned_terminology or f"{terminology}_{version}",
    )


def _served_channel(row: dict[str, Any], version: str, preferred: str) -> ReleaseChannel:
    tags = row.get("tags")
    tags = tags if isinstance(tags, dict) else {}
    channels = {channel for channel in RELEASE_CHANNELS if tags.get(channel) == "true"}
    if preferred in channels:
        return validate_channel(preferred)
    if len(channels) != 1:
        raise _not_available(
            "EVS does not identify this release's channel",
            version,
            next_step="Retry after its metadata is corrected",
        )
    return validate_channel(channels.pop())


def _one_release_row(
    rows: list[dict[str, Any]], requested: str, next_step: str = CHANNEL_NEXT_STEP
) -> dict[str, Any]:
    versions = [str(row.get("version") or "") for row in rows]
    if len(rows) != 1:
        raise _not_available(
            f"EVS lists {len(rows)} releases as latest, not exactly one",
            requested,
            versions,
            next_step,
        )
    (row,) = rows
    if not versions[0]:
        raise _not_available("The latest release has no version", requested, next_step=next_step)
    return row


def current_terminologies(rows: list[dict[str, Any]], channel: str) -> list[dict[str, Any]]:
    """One current row per terminology; NCIt's latest flag is scoped by channel."""

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        terminology = str(row.get("terminology") or "")
        if not terminology:
            raise _not_available(
                "EVS listed a release without a terminology", "terminology listing"
            )
        grouped.setdefault(terminology, []).append(row)
    return [
        _one_release_row(_current_rows(entries, terminology, channel), terminology)
        for terminology, entries in grouped.items()
    ]


def _current_rows(
    rows: list[dict[str, Any]], terminology: str, channel: str
) -> list[dict[str, Any]]:
    current = []
    for row in rows:
        if row.get("latest") is not True:
            continue
        if terminology == "ncit":
            tags = row.get("tags") or {}
            if not isinstance(tags, dict):
                raise _not_available("EVS returned invalid current release tags", terminology)
            if tags.get(channel) != "true":
                continue
        current.append(row)
    return current


@dataclass(frozen=True, slots=True)
class RegistryState:
    """The generation date of the caDSR export (A3.8)."""

    generated_at: str
    source_distribution: str

    def to_dict(self) -> RegistryReleaseResult:
        return {
            "published": False,
            "generatedAt": self.generated_at,
            "sourceDistribution": self.source_distribution,
        }


class RegistryMetadataError(ValueError):
    """The registry supplied unusable export metadata."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.details = {"surface": "cadsr"}


def _generation_date(value: str) -> str:
    """Validate an ISO date; the export listing is local time at minute precision."""

    if not isinstance(value, str) or not value.strip():
        raise RegistryMetadataError("The caDSR generation date is missing or not text")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None or parsed.isoformat(timespec="minutes") != value:
            raise ValueError
        return value
    except ValueError, OverflowError:
        raise RegistryMetadataError("The caDSR generation date is invalid") from None


def registry_state(
    generation_date: str,
    *,
    source_distribution: str,
) -> RegistryState:
    """Validate the export folder's local date-time at minute precision and preserve it."""

    return RegistryState(
        generated_at=_generation_date(generation_date),
        source_distribution=source_distribution,
    )
