"""Selected recording at the operator CLI, using only an owned loopback upstream.

Given a permitted selection and retained evidence, when the operator records it, then
only its complete plan is contacted and only its declared outputs change. The receiver
observes TCP/HTTP contacts; it does not inspect unrelated processes or upstream hosts.
"""

import json
import sys

import pytest
import yaml
from http_receiver import PRODUCT_USER_AGENT, WireReceiver

from nci_sip_acceptance import environments, record, request_catalogue

REFUSED_EXIT = 2
PIN_QUERY = "/api/v1/metadata/terminologies?terminology=ncit&latest=true&tag=monthly"


def release(version="26.09d"):
    return [
        {
            "terminology": "ncit",
            "terminologyVersion": f"ncit_{version}",
            "version": version,
            "latest": True,
            "tags": {"monthly": "true"},
        }
    ]


def reply(body, status=200, headers=""):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return (
        f"HTTP/1.1 {status} Test\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n{headers}\r\n".encode()
        + raw
    )


def inputs(directory, origin, *, frozen=None):
    section = {
        "evs": {
            "release": "ncit_26.09d",
            "concepts": {
                "base": ["code", "name"],
                "include": {"minimal": []},
                "default": "minimal",
                "relations": ["children"],
            },
        },
        "surfaces": {"evs": "https://historical.example"},
        "record": {
            "requests": [
                {"fixture": "recorded/evs/selected.json", "surface": "evs", "path": "/selected"},
                {"fixture": "recorded/evs/untouched.json", "surface": "evs", "path": "/untouched"},
            ],
            "frozen": frozen or {},
            "concepts": {"minimal": ["C1"]},
        },
    }
    (directory / "manifest.yaml").write_text(yaml.safe_dump(section))
    target = directory / "recorded/evs"
    target.mkdir(parents=True)
    for name in ("selected", "untouched"):
        document = {
            "kind": "recorded",
            "recorded_on": "2026-10-02",
            "origin": "https://historical.example",
            "request": {"surface": "evs", "method": "GET", "path": f"/{name}"},
            "response": {"status": 200, "headers": {}, "body": {"version": "26.09d", "name": name}},
        }
        (target / f"{name}.json").write_text(json.dumps(document) + "\n")
    concepts = target / "concepts"
    concepts.mkdir()
    (concepts / "C1.json").write_text(
        json.dumps(
            {
                "kind": "recorded",
                "recorded_on": "2026-10-02",
                "request": {
                    "surface": "evs",
                    "method": "GET",
                    "path": "/api/v1/concept/ncit_26.09d/C1",
                    "params": {"include": ["minimal"]},
                },
                "response": {"status": 200, "body": {"code": "C1", "name": "one"}},
            }
        )
    )
    origins = dict.fromkeys(environments.SURFACES)
    origins["evs"] = origin
    policy = directory.parent / "environment.yaml"
    policy.write_text(yaml.safe_dump({"allowed": origins, "environments": {"local": origins}}))
    declaration = yaml.safe_load(request_catalogue.POLICY.read_text())
    declaration.update(
        includes=["minimal"],
        relations=["children"],
        exact=[
            "recorded/evs/selected.json",
            "recorded/evs/untouched.json",
        ],
    )
    (directory.parent / "requests.yaml").write_text(yaml.safe_dump(declaration))
    return policy


def invoke(monkeypatch, directory, policy, *selection):
    monkeypatch.setattr(environments, "POLICY", policy)
    monkeypatch.setattr(request_catalogue, "POLICY", directory.parent / "requests.yaml")
    monkeypatch.setattr(request_catalogue, "MANIFEST", directory / "manifest.yaml")
    monkeypatch.setenv(environments.VARIABLE, "local")
    monkeypatch.setattr(
        sys, "argv", ["acceptance-record", "--fixtures", str(directory), *selection]
    )
    return record.main()


def saved(directory):
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


def test_cli_records_only_selected_request_and_keeps_untouched_bytes(tmp_path, monkeypatch, capsys):
    with WireReceiver(
        [
            reply(release()),
            reply(b'{ "version":"26.09d", "name":"fresh" }\n'),
        ]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        before = saved(root)
        result = invoke(
            monkeypatch, root, policy, "--surface", "evs", "--request", "recorded/evs/selected.json"
        )
        assert result == 0, capsys.readouterr().err
        assert [request[1] for request in receiver.requests] == [
            PIN_QUERY,
            "/selected",
        ]
        assert all(
            dict(request[2])["User-Agent"] == PRODUCT_USER_AGENT for request in receiver.requests
        )
        after = saved(root)
        assert {
            name: raw for name, raw in after.items() if name != "recorded/evs/selected.json"
        } == {name: raw for name, raw in before.items() if name != "recorded/evs/selected.json"}
        new = json.loads(after["recorded/evs/selected.json"])
        assert new["response"]["body"] == {"version": "26.09d", "name": "fresh"}
        assert new["origin"] == receiver.origin
        assert new["recorded_on"] != "2026-10-02"


@pytest.mark.parametrize(
    "selection,reason",
    [
        (("--surface", "evs"), "request selection"),
        (("--request", "recorded/evs/selected.json"), "surface selection"),
        (("--surface", "evs", "--request", "missing.json"), "unknown request"),
        (("--surface", "cadsr", "--request", "recorded/evs/selected.json"), "forbidden surface"),
        (("--surface", "evs", "--request", "recorded/evs/selected.json"), "frozen request"),
    ],
)
def test_cli_refuses_entire_invalid_selection_before_contact(
    tmp_path, monkeypatch, capsys, selection, reason
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(
            root,
            receiver.origin,
            frozen={"recorded/evs/selected.json": "historical oversized evidence"},
        )
        before = saved(root)
        assert invoke(monkeypatch, root, policy, *selection) == REFUSED_EXIT
        assert reason in capsys.readouterr().err
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize(
    "payload,status,paths",
    [
        (
            release("26.10d"),
            200,
            [PIN_QUERY],
        ),
        ({"version": "26.09d"}, 500, [PIN_QUERY, "/selected"]),
        ({"version": "26.10d"}, 200, [PIN_QUERY, "/selected"]),
        (b"not JSON", 200, [PIN_QUERY, "/selected"]),
    ],
)
def test_cli_pin_or_fetch_failure_preserves_every_output(
    tmp_path, monkeypatch, capsys, payload, status, paths
):
    replies = (
        [reply(payload)]
        if len(paths) == 1
        else [
            reply(release()),
            reply(payload, status),
        ]
    )
    with WireReceiver(replies) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        before = saved(root)
        assert (
            invoke(
                monkeypatch,
                root,
                policy,
                "--surface",
                "evs",
                "--request",
                "recorded/evs/selected.json",
            )
            == REFUSED_EXIT
        )
        assert [request[1] for request in receiver.requests] == paths
        assert saved(root) == before
        assert capsys.readouterr().err
