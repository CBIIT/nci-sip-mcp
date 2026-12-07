"""Unselected recorder invocations leave live targets and historical fixtures untouched."""

import json
import subprocess
import sys
from contextlib import ExitStack
from http.client import HTTPException

import pytest
import yaml
from http_receiver import WireReceiver

from nci_sip_acceptance import record, record_selection
from nci_sip_acceptance.record import FIXTURES, stale, write
from nci_sip_mcp.errors import PlatformError, RequestPolicyError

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


def tree(directory):
    return {
        path.relative_to(directory).as_posix(): path.read_bytes() if path.is_file() else None
        for path in directory.rglob("*")
    }


@pytest.mark.parametrize("invocation", ["default", "fixtures"])
def test_recorder_cli_refuses_without_contacts_or_fixture_changes(tmp_path, invocation):
    with ExitStack() as stack:
        receiver = None
        if invocation == "fixtures":
            reply = json.dumps(PINNED).encode()
            release_reply = (
                f"HTTP/1.1 200 OK\r\nContent-Length: {len(reply)}\r\n\r\n".encode() + reply
            )
            receiver = stack.enter_context(WireReceiver([release_reply]))
            section = manifest(concepts={}, samples=[])
            section["surfaces"] = {"evs": receiver.origin}
            write_manifest(tmp_path, section)
            write(tmp_path, {"recorded/evs/preserved.json": {"recorded_on": "2026-10-02"}})
        directory = FIXTURES if invocation == "default" else tmp_path
        before = tree(directory)
        arguments = {
            "default": [],
            "fixtures": ["--fixtures", str(tmp_path)],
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
        assert result.stderr == ("Recording failed: explicit request selection is required.\n")
        if receiver is not None:
            assert receiver.contacts == 0 and receiver.requests == []
        assert tree(directory) == before


def test_recorder_help_describes_selection_without_recording():
    result = subprocess.run(
        [sys.executable, "-m", "nci_sip_acceptance.record", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--surface" in result.stdout and "--request" in result.stdout
    assert "separate owner decision" in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize(
    "error,message",
    [
        (RequestPolicyError("authorization"), "Controlled upstream request refused."),
        (
            PlatformError("upstream_unavailable", "private-platform-cause"),
            "recording release discovery failed",
        ),
        (OSError("private-io-cause"), "recording I/O or decoding failed"),
        (HTTPException("private-http-cause"), "recording transport or upstream validation failed"),
    ],
)
def test_operator_failure_reports_the_safe_next_step_not_a_private_cause(
    tmp_path, monkeypatch, capsys, error, message
):
    # The public CLI owns the exit/output contract; the operational failure is injected
    # at its public executor, without contacting a real service or exposing exception text.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "acceptance-record",
            "--fixtures",
            str(tmp_path),
            "--surface",
            "evs",
            "--request",
            "recorded/evs/selected.json",
        ],
    )
    monkeypatch.setattr(record_selection, "preflight", lambda *_: object())

    def failed(_selected):
        raise error

    monkeypatch.setattr(record_selection, "execute", failed)
    assert record.main() == REFUSED_EXIT
    observed = capsys.readouterr()
    assert (observed.out, observed.err) == ("", f"Recording failed: {message}.\n")
