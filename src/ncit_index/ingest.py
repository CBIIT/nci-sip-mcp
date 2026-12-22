"""Source records at the index ingestion boundary, before storage projection."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from tempfile import TemporaryFile
from typing import TextIO


@dataclass(frozen=True, slots=True)
class SourceRelease:
    source: str
    version: str
    date: str | None = None


@dataclass(frozen=True, slots=True)
class SourceRecord:
    key: str
    fields: tuple[tuple[str, str], ...]
    preferred_field: str | None = None
    status: str | None = None
    payload: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SourcePage:
    release: SourceRelease
    records: tuple[SourceRecord, ...]
    total: int
    continuation: str | None = None
    expected_count: int | None = None


class IngestError(ValueError):
    """The supplied pages do not establish a complete, single-source release."""


class DuplicateKeyError(IngestError):
    """One key appears twice in the release."""


def _append(page: SourcePage, release: SourceRelease, seen: set[str], spool: TextIO) -> None:
    if (page.release.source, page.release.version) != (release.source, release.version):
        raise IngestError("index page source or version did not match the selected release")
    if page.expected_count is not None and len(page.records) != page.expected_count:
        raise IngestError("index page was incomplete or exceeded its total; retry the build")
    for record in page.records:
        if not record.key:
            raise IngestError("index page contains a missing record key")
        if record.key in seen:
            raise DuplicateKeyError("index pages contain a duplicate record key")
        seen.add(record.key)
        spool.write(
            json.dumps(
                {
                    "key": record.key,
                    "fields": record.fields,
                    "preferred_field": record.preferred_field,
                    "status": record.status,
                    "payload": record.payload,
                }
            )
            + "\n"
        )


def _check_end(page: SourcePage, size: int, cursors: set[str]) -> None:
    cursor = page.continuation
    if cursor is not None and (not cursor or cursor in cursors or not page.records):
        raise IngestError("index page continuation stalled before completion")
    if size > page.total or (cursor is None) != (size == page.total):
        raise IngestError("index page was incomplete or exceeded its total; retry the build")


def _check_total(total: int, expected: int) -> None:
    if type(total) is not int or total < 1:
        raise IngestError("index search page has no positive integer total")
    if total != expected:
        raise IngestError("index page total changed during the build; retry the build")


def _reconcile(
    release: SourceRelease,
    read_page: Callable[[str | None], SourcePage],
    spool: TextIO,
    progress: Callable[[int, int, int], None] | None,
) -> None:
    seen: set[str] = set()
    cursors: set[str] = set()
    page = read_page(None)
    total = page.total
    pages = 0
    while True:
        _check_total(page.total, total)
        _append(page, release, seen, spool)
        _check_end(page, len(seen), cursors)
        pages += 1
        if progress and (pages % 10 == 0 or len(seen) == total):
            progress(pages, len(seen), total)
        if page.continuation is None:
            return
        cursors.add(page.continuation)
        page = read_page(page.continuation)


def _record(line: str) -> SourceRecord:
    payload = json.loads(line)
    payload["fields"] = tuple((label, text) for label, text in payload["fields"])
    return SourceRecord(**payload)


@contextmanager
def reconcile_pages(
    release: SourceRelease,
    read_page: Callable[[str | None], SourcePage],
    *,
    progress: Callable[[int, int, int], None] | None = None,
) -> Iterator[Iterator[SourceRecord]]:
    """Expose records only after every page reconciles, without opening an index."""
    if not release.source.strip() or not release.version.strip():
        raise IngestError("index source and release version must be pinned")
    with TemporaryFile(mode="w+t", encoding="utf-8") as spool:
        _reconcile(release, read_page, spool, progress)
        spool.seek(0)
        yield (_record(line) for line in spool)
