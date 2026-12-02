"""The disabled recorder leaves live targets and historical fixtures untouched."""

import json
import subprocess
import sys

import pytest
import yaml
from http_receiver import WireReceiver

from nci_sip_acceptance.record import stale, write

PINNED = [{"terminology": "ncit", "terminologyVersion": "ncit_26.09d"}]
REFUSED_EXIT = 2


def manifest(**record_section):
    return {
        "evs": {
            "release": "ncit_26.09d",
            "concepts": {
                "base": ["code", "name"],
                "default": "minimal",
                "include": {"minimal": [], "synonyms": ["synonyms"], "full": ["synonyms", "maps"]},
                "relations": ["maps"],
            },
        },
        "surfaces": {"evs": "https://evs.example"},
        "record": {
            "requests": [
                {
                    "fixture": "recorded/evs/version.json",
                    "surface": "evs",
                    "path": "/api/v1/version?detail=all",
                    "ignored": {"verbose": "evidence"},
                }
            ],
            "concepts": {"full": ["C1", "C2"]},
            "samples": ["/api/v1/concept/ncit_26.09d?list=C1,C2&include=synonyms"],
        }
        | record_section,
    }


def test_files_the_manifest_does_not_produce_are_named(tmp_path):
    write(
        tmp_path,
        {
            "recorded/evs/version.json": {},
            "recorded/evs/old.json": {},
            "crafted/OP-E06/old.json": {"derived_from": "recorded/evs/old.json"},
            "crafted/A1/hand.json": {"kind": "crafted"},
        },
    )

    assert stale(tmp_path, manifest()) == [
        "recorded/evs/old.json: not produced by manifest.yaml; remove it or add it there",
        "crafted/OP-E06/old.json: not produced by manifest.yaml; remove it or add it there",
    ]


def write_manifest(tmp_path, section):
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "manifest.yaml").write_text(yaml.safe_dump(section), encoding="utf-8")


@pytest.mark.parametrize("invocation", ["default", "fixtures", "help"])
def test_recorder_cli_refuses_without_contacts_or_fixture_changes(tmp_path, invocation):
    reply = json.dumps(PINNED).encode()
    release_reply = f"HTTP/1.1 200 OK\r\nContent-Length: {len(reply)}\r\n\r\n".encode() + reply
    with WireReceiver([release_reply]) as receiver:
        section = manifest(concepts={}, samples=[])
        section["surfaces"] = {"evs": receiver.origin}
        write_manifest(tmp_path, section)
        before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
        arguments = {
            "default": [],
            "fixtures": ["--fixtures", str(tmp_path)],
            "help": ["--help"],
        }[invocation]
        result = subprocess.run(  # noqa: S603 - fixed CLI, owned fixture directory and loopback.
            [sys.executable, "-m", "nci_sip_acceptance.record", *arguments],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == REFUSED_EXIT, result.stdout + result.stderr
        assert result.stdout == ""
        assert (
            "recording is disabled until selected recording is implemented (#449)" in result.stderr
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before
