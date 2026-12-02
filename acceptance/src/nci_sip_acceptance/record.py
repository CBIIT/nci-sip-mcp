"""Fixture inventory and local writers; live recording is disabled until #449.

Historical manifest origins are evidence, not permission to contact those services.
The recorder CLI refuses before reading the manifest or opening a connection.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from nci_sip_acceptance.fixture_server import CONCEPTS, MANIFEST

if TYPE_CHECKING:
    from collections.abc import Iterable

type Params = dict[str, list[str]]

FIXTURES = Path(__file__).parents[2] / "fixtures"
RECORDED = "recorded"
# Payload fields that name the release or version of the content they carry: a concept's
# `version`, a map's `sourceTerminologyVersion`.
RELEASE_FIELDS = ("version", "sourceTerminologyVersion")
# Release discovery and the API version: what names releases rather than serving content
# from one, and needs no pinned form.
DISCOVERY = frozenset(
    {
        "recorded/evs/version.json",
        "recorded/evs/terminologies.json",
        "recorded/evs/release-monthly.json",
        "recorded/evs/release-weekly.json",
    }
)


@dataclass(frozen=True, slots=True)
class Planned:
    """One historical request declaration and the fixture file it identifies."""

    file: str
    surface: str
    path: str
    params: Params
    # Parameters the service is shown to ignore, with the evidence (fixture_server.py).
    ignored: dict[str, str] = field(default_factory=dict)
    status: int = HTTPStatus.OK
    method: str = "GET"
    headers: dict[str, str] | None = None
    body: Any = None
    # A form-encoded body, each field with its text; in place of `body`.
    form: dict[str, str] | None = None


def _split(target: str) -> tuple[str, Params]:
    url = urlsplit(target)
    return url.path, parse_qs(url.query, keep_blank_values=True)


def plan(manifest: dict[str, Any]) -> list[Planned]:
    """The historical request inventory declared by the manifest; no execution authority."""

    record, release = manifest["record"], manifest["evs"]["release"]
    planned = [
        Planned(
            entry["fixture"],
            entry["surface"],
            *_split(entry["path"]),
            entry.get("ignored", {}),
            entry.get("status", HTTPStatus.OK),
            entry.get("method", "GET"),
            entry.get("headers"),
            entry.get("body"),
            entry.get("form"),
        )
        for entry in record.get("requests", [])
    ]
    for include, codes in record.get("concepts", {}).items():
        planned += [
            Planned(
                f"{RECORDED}/evs/{CONCEPTS}/{code}.json",
                "evs",
                f"/api/v1/concept/{release}/{code}",
                {"include": [include]},
            )
            for code in codes
        ]
    return planned


def request_of(planned: Planned) -> dict[str, Any]:
    """The request a planned recording's fixture holds, as the fixture server matches it."""

    request: dict[str, Any] = {
        "surface": planned.surface,
        "method": planned.method,
        "path": planned.path,
    }
    optional = {
        "params": planned.params,
        "headers": planned.headers,
        "body": planned.body,
        "form": planned.form,
        "ignored": planned.ignored,
    }
    return request | {key: value for key, value in optional.items() if value}


def reported_releases(payload: Any) -> set[str]:
    """Every release or version a payload reports for its content, at any depth, a SPARQL
    result's bound value included."""

    if isinstance(payload, list):
        return set().union(*map(reported_releases, payload))
    if not isinstance(payload, dict):
        return set()
    own = {str(bound(payload[key])) for key in RELEASE_FIELDS if key in payload}
    return own.union(*map(reported_releases, payload.values()))


def bound(value: Any) -> Any:
    """A value as it reads: a SPARQL result's binding ({ type, value }) by its value."""

    is_binding = isinstance(value, dict) and set(value) >= {"type", "value"}
    return value["value"] if is_binding else value


def stale(root: Path, manifest: dict[str, Any]) -> list[str]:
    """Files under the recorded surfaces, and derived fixtures, that the manifest does
    not produce."""

    planned = plan(manifest)
    produced = {each.file for each in planned}
    produced |= {entry["fixture"] for entry in manifest["record"].get("derived", [])}
    found = [*_recorded_files(root, {each.surface for each in planned}), *_derived_files(root)]
    return [
        f"{name}: not produced by {MANIFEST}; remove it or add it there"
        for path in found
        if (name := path.relative_to(root).as_posix()) not in produced
    ]


def _recorded_files(root: Path, surfaces: set[str]) -> list[Path]:
    return [
        path
        for surface in sorted(surfaces)
        for path in sorted((root / RECORDED / surface).rglob("*.json"))
    ]


def _derived_files(root: Path) -> list[Path]:
    return [
        path
        for path in sorted(root.glob("crafted/**/*.json"))
        if "derived_from" in json.loads(path.read_text(encoding="utf-8"))
    ]


def write(root: Path, documents: dict[str, dict[str, Any]]) -> None:
    for file, document in documents.items():
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def main(arguments: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live fixture recording is disabled until #449.")
    parser.add_argument("--fixtures", type=Path, default=FIXTURES, help="the fixture directory")
    parser.parse_args(arguments)
    sys.stderr.write(
        "Fixture recording is disabled until selected recording is implemented (#449).\n"
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
