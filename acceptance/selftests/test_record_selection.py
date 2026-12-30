"""Selected recording at the operator CLI, using only an owned loopback upstream.

Given a permitted selection and retained evidence, when the operator records it, then
only its complete plan is contacted and only its declared outputs change. The receiver
observes TCP/HTTP contacts; it does not inspect unrelated processes or upstream hosts.
"""

import base64
import json
import os
import shutil
import sys
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from http import HTTPStatus
from pathlib import Path

import pytest
import yaml
from http_receiver import PRODUCT_USER_AGENT, WireReceiver
from recorder_evidence import observe_recorder

from nci_sip_acceptance import environments, record, request_catalogue
from nci_sip_acceptance.fixture_server import FixtureServer, load_fixtures
from nci_sip_acceptance.request_authorization import Authorization, Limits
from nci_sip_acceptance.request_transport import ERROR_BYTES
from nci_sip_mcp.errors import RequestPolicyError
from nci_sip_mcp.http_client import HttpClient
from nci_sip_mcp.request_policy import Exchange

REFUSED_EXIT = 2
PIN_QUERY = "/api/v1/metadata/terminologies?terminology=ncit&latest=true&tag=monthly"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("NCI_SIP_") or environments.external_runtime_setting(key):
            monkeypatch.delenv(key)


class CaptureDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        # A synthetic local offset makes an omitted UTC selector observably wrong.
        return cls(2026, 10, 3, tzinfo=UTC).astimezone(tz or timezone(timedelta(hours=-8)))


@pytest.fixture(autouse=True)
def captured_date(monkeypatch):
    monkeypatch.setattr("nci_sip_acceptance.record_selection.datetime", CaptureDatetime)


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


def invoke(monkeypatch, directory, policy, *selection, reviewed_manifest=None):
    monkeypatch.setattr(environments, "POLICY", policy)
    monkeypatch.setattr(request_catalogue, "POLICY", directory.parent / "requests.yaml")
    monkeypatch.setattr(
        request_catalogue, "MANIFEST", reviewed_manifest or directory / "manifest.yaml"
    )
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


def local_recipe(root, **overrides):
    row = {
        "fixture": "crafted/local.json",
        "from": "recorded/evs/untouched.json",
        "path": "/derived",
        "requirement": "OP-E06",
    } | overrides
    manifest = root / "manifest.yaml"
    section = yaml.safe_load(manifest.read_text())
    section["record"]["derived"] = [row]
    manifest.write_text(yaml.safe_dump(section))
    return row


@pytest.mark.parametrize("framing", ["length", "chunked"])
def test_cli_records_only_selected_request_and_keeps_untouched_bytes(
    tmp_path, monkeypatch, capsys, framing
):
    raw = b'{ "version":"26.09d", "name":"fresh" }\n'
    headers = (
        "SeT-CoOkIe: recording-cookie-sentinel\r\nX-Observed: retained\r\n"
        "Connection: close\r\nContent-Encoding: identity\r\n"
    )
    response = reply(raw, headers=headers)
    if framing == "chunked":
        response = (
            (
                "HTTP/1.1 200 Test\r\nContent-Type: application/json\r\n"
                "Transfer-Encoding: chunked\r\n" + headers + f"\r\n{len(raw):x}\r\n"
            ).encode()
            + raw
            + b"\r\n0\r\n\r\n"
        )
    with WireReceiver([reply(release()), response]) as receiver:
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
            dict(request[2])["user-agent"] == PRODUCT_USER_AGENT for request in receiver.requests
        )
        after = saved(root)
        assert {
            name: raw for name, raw in after.items() if name != "recorded/evs/selected.json"
        } == {name: raw for name, raw in before.items() if name != "recorded/evs/selected.json"}
        new = json.loads(after["recorded/evs/selected.json"])
        assert new["response"]["body"] == {"version": "26.09d", "name": "fresh"}
        assert new["response"]["headers"] == {
            "content-type": "application/json",
            "x-observed": "retained",
        }
        assert base64.b64decode(new["raw_body"], validate=True) == raw
        assert "recording-cookie-sentinel" not in after["recorded/evs/selected.json"].decode()
        assert new["origin"] == receiver.origin
        assert new["recorded_on"] != "2026-10-02"
        observed = capsys.readouterr()
        assert (observed.out, observed.err) == (
            "Selected outputs changed: recorded/evs/selected.json\n",
            "",
        )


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


@pytest.mark.parametrize("select_manifest", [False, True])
def test_affected_crafted_digest_requires_explicit_manifest_output(
    tmp_path, monkeypatch, capsys, select_manifest
):
    from nci_sip_acceptance import craft  # noqa: PLC0415 - local generator input.

    def generated(directory):
        source = json.loads((directory / "recorded/evs/selected.json").read_bytes())
        return {
            "crafted/in-memory.json": {
                "kind": "crafted",
                "requirement": "OP-E06",
                "request": {"surface": "evs", "method": "GET", "path": "/in-memory"},
                "response": source["response"],
            }
        }

    monkeypatch.setattr(craft, "craft", generated)
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["crafted"] = craft.digest(generated(root))
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        selection = ["--surface", "evs", "--request", "recorded/evs/selected.json"]
        if select_manifest:
            selection += ["--request", "manifest.yaml"]
        result = invoke(monkeypatch, root, policy, *selection)
        assert result == (0 if select_manifest else REFUSED_EXIT), capsys.readouterr().err
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]
        if select_manifest:
            assert yaml.safe_load(manifest.read_text())["crafted"] == craft.digest(generated(root))
            assert (root / "recorded/evs/untouched.json").read_bytes() == before[
                "recorded/evs/untouched.json"
            ]
        else:
            assert saved(root) == before


def test_insufficient_retained_sample_projection_is_refused_before_contact(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["samples"] = ["/api/v1/concept/ncit_26.09d/C1/children"]
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        assert (
            invoke(
                monkeypatch,
                root,
                policy,
                "--surface",
                "evs",
                "--request",
                "recorded/evs/concepts/C1.json",
            )
            == REFUSED_EXIT
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before
        assert "insufficient retained inputs" in capsys.readouterr().err


def test_selected_derivation_keeps_exact_query_parameters(tmp_path, monkeypatch, capsys):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["derived"] = [
            {
                "fixture": "crafted/local.json",
                "from": "recorded/evs/untouched.json",
                "path": "/derived?key=A&key=B&empty=",
                "requirement": "OP-E06",
            }
        ]
        manifest.write_text(yaml.safe_dump(section))
        (root / "crafted").mkdir()
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", "crafted/local.json")
            == 0
        ), capsys.readouterr().err
        request = json.loads((root / "crafted/local.json").read_bytes())["request"]
        assert request == {
            "surface": "evs",
            "method": "GET",
            "path": "/derived",
            "params": {"key": ["A", "B"], "empty": [""]},
        }
        assert receiver.contacts == 0


@pytest.mark.parametrize("setting", ["NCI_SIP_EVS_LICENSE_KEY", "NO_PROXY"])
def test_inherited_credential_or_proxy_is_refused_without_leaking_its_value(
    tmp_path, monkeypatch, capsys, setting
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        monkeypatch.setenv(setting, "private-sentinel-do-not-log")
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
        assert "private-sentinel-do-not-log" not in capsys.readouterr().err
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_existing_recorder_ownership_refuses_a_second_run_without_contact(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        lock = tmp_path / "fixtures.recording.lock"
        lock.write_bytes(b"retained other recorder ownership")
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
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before
        assert lock.read_bytes() == b"retained other recorder ownership"
        assert capsys.readouterr().err


def test_interruption_preserves_outputs_releases_ownership_and_allows_retry(
    tmp_path, monkeypatch, capsys
):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415 - exchange injection.

    payload = {"version": "26.09d", "name": "fresh"}
    with WireReceiver([reply(release()), reply(release()), reply(payload)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        before = saved(root)
        selection = ("--surface", "evs", "--request", "recorded/evs/selected.json")
        with monkeypatch.context() as injected:

            def interrupted(*_args):
                raise KeyboardInterrupt

            injected.setattr(record_selection, "_fetch", interrupted)
            with pytest.raises(KeyboardInterrupt):
                invoke(monkeypatch, root, policy, *selection)
        assert saved(root) == before
        assert not (tmp_path / "fixtures.recording.lock").exists()
        assert invoke(monkeypatch, root, policy, *selection) == 0, capsys.readouterr().err
        assert (
            json.loads((root / "recorded/evs/selected.json").read_bytes())["response"]["body"]
            == payload
        )
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, PIN_QUERY, "/selected"]


def test_identical_recording_repeat_has_no_duplicate_or_unselected_changes(
    tmp_path, monkeypatch, capsys
):
    payload = {"version": "26.09d", "name": "fresh"}
    with WireReceiver(
        [reply(release()), reply(payload), reply(release()), reply(payload)]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        selection = ("--surface", "evs", "--request", "recorded/evs/selected.json")
        assert invoke(monkeypatch, root, policy, *selection) == 0, capsys.readouterr().err
        first = saved(root)
        assert invoke(monkeypatch, root, policy, *selection) == 0, capsys.readouterr().err
        assert saved(root) == first
        assert [request[1] for request in receiver.requests] == [
            PIN_QUERY,
            "/selected",
            PIN_QUERY,
            "/selected",
        ]


@pytest.mark.parametrize("body", [None, "literal text", False, 7])
def test_recorded_json_scalar_replays_as_the_same_upstream_value(
    tmp_path, monkeypatch, capsys, body
):
    with WireReceiver([reply(release()), reply(body)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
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
            == 0
        ), capsys.readouterr().err
    # Recording requires a clean environment. Replay uses urllib's import-time proxy
    # handler, which checks the loopback exemption at request time.
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1")
    with FixtureServer(load_fixtures(root)) as fixture:
        client = HttpClient(
            fixture.base_url("evs"),
            label="EVS",
            user_agent=PRODUCT_USER_AGENT,
            timeout_seconds=1,
            max_attempts=1,
            retry_backoff_seconds=0,
            max_response_bytes=1024,
            size_bound="test",
        )
        received = client.get_json("/selected")
        assert (type(received), received) == (type(body), body)


def test_local_derivation_can_read_a_frozen_held_surface_without_authorizing_contact(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        source_name = "recorded/ssis-sparql/held.json"
        source_path = root / source_name
        source_path.parent.mkdir(parents=True)
        source = json.loads((root / "recorded/evs/untouched.json").read_bytes())
        source["request"] = {"surface": "ssis-sparql", "method": "GET", "path": "/held"}
        source_path.write_text(json.dumps(source))
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["requests"].append(
            {"fixture": source_name, "surface": "ssis-sparql", "path": "/held"}
        )
        section["record"]["derived"] = [
            {
                "fixture": "crafted/new/held.json",
                "from": source_name,
                "path": "/derived",
                "requirement": "OP-S01",
            }
        ]
        section["record"]["frozen"] = {source_name: "retained held input; never fetch"}
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        assert (
            invoke(
                monkeypatch, root, policy, "--surface", "evs", "--request", "crafted/new/held.json"
            )
            == 0
        ), capsys.readouterr().err
        after = saved(root)
        assert {
            name: raw for name, raw in after.items() if name != "crafted/new/held.json"
        } == before
        assert json.loads(after["crafted/new/held.json"])["response"] == source["response"]
        assert receiver.contacts == 0 and receiver.requests == []


def test_inputs_changed_after_preflight_are_not_recorded_or_reset(tmp_path, monkeypatch, capsys):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415 - intervening external edit.

    original = record_selection.execute
    changed = b"external editor's bytes, not the recorder's"

    def external_edit(selected):
        (selected.root / "recorded/evs/untouched.json").write_bytes(changed)
        return original(selected)

    monkeypatch.setattr(record_selection, "execute", external_edit)
    with WireReceiver() as receiver:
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
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before | {"recorded/evs/untouched.json": changed}
        assert "inputs changed after preflight" in capsys.readouterr().err


def test_named_historical_forms_are_exactly_the_frozen_inventory():
    section = yaml.safe_load((record.FIXTURES / "manifest.yaml").read_text())["record"]
    assert set(section["frozen"]) == {
        "recorded/ssis-sparql/data-elements-c2991-descendants.json",
        "recorded/ssis-sparql/data-elements-c2991.json",
        "recorded/ssis-sparql/values-c2991.json",
        "recorded/ssis-sparql/data-elements-statuses-c2991-descendants.json",
        "recorded/ssis-sparql/data-elements-statuses-c2991.json",
        "recorded/ssis-sparql/data-elements-roles-c2991.json",
        "recorded/ssis-sparql/data-elements-roles-c2991-descendants.json",
        "recorded/ssis-sparql/data-elements-statuses-c25332-descendants.json",
        "recorded/ssis-sparql/data-elements-roles-c25332-descendants.json",
        "recorded/ssis-sparql/query-refused.json",
        "recorded/ssis-sparql/graph-identities-direct.json",
        "recorded/ssis-sparql/graph-identities.json",
        "recorded/ssis/graph-names.json",
        "recorded/ssis/graph-names-html.json",
        "recorded/ssis/graph-names-without-limit.json",
        "recorded/ssis/data-elements-of-dec-2226947.json",
        "recorded/ssis/data-elements-without-dec.json",
        "recorded/ssis/data-elements-of-object-class-c25190.json",
    }


@pytest.mark.parametrize(
    "path,value,reason",
    [
        (("record", "frozen"), [], "input mapping"),
        (("record", "frozen"), {"missing.json": "unknown"}, "unknown frozen request"),
        (("record", "frozen"), {"recorded/evs/untouched.json": ""}, "input text"),
        (("record", "requests"), {}, "input rows"),
        (("record", "samples"), [7], "sample declarations"),
        (
            ("record", "samples"),
            {"/api/v1/concept/ncit_26.09d/C1?include=minimal": "not a list"},
            "sample declarations",
        ),
        (("record", "samples"), ["/not-a-concept"], "concept sample path"),
        (("record", "requests", 0, "path"), "https://wrong.example/selected", "request path"),
        (("record", "requests", 0, "status"), 99, "expected recording HTTP status"),
        (("record", "requests", 0, "status"), 600, "expected recording HTTP status"),
        (("record", "requests", 0, "status"), 200.0, "expected recording HTTP status"),
        (("record", "derived"), [{"fixture": "crafted/local.json"}], "incomplete derived request"),
        (
            ("record", "derived"),
            [
                {
                    "fixture": "crafted/local.json",
                    "from": "recorded/evs/untouched.json",
                    "path": "/derived",
                    "requirement": "OP-E06",
                }
            ]
            * 2,
            "duplicate derived output",
        ),
        (
            ("record", "derived"),
            [
                {
                    "fixture": "crafted/local.json",
                    "from": "missing.json",
                    "path": "/derived",
                    "requirement": "OP-E06",
                }
            ],
            "source declaration",
        ),
        (
            ("record", "derived"),
            [
                {
                    "fixture": "crafted/local.json",
                    "from": "recorded/evs/selected.json",
                    "path": "/derived",
                    "requirement": "OP-E06",
                }
            ],
            "dependent derived output",
        ),
    ],
)
def test_invalid_complete_plan_declarations_refuse_before_contact(
    tmp_path, monkeypatch, capsys, path, value, reason
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        node = section
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        manifest.write_text(yaml.safe_dump(section))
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
        assert reason in capsys.readouterr().err
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize(
    "selection,reason",
    [
        (("--surface", "unknown", "--request", "recorded/evs/selected.json"), "unknown surface"),
        (
            ("--surface", "evs", "--surface", "evs", "--request", "recorded/evs/selected.json"),
            "duplicate surface",
        ),
        (
            (
                "--surface",
                "evs",
                "--request",
                "recorded/evs/selected.json",
                "--request",
                "recorded/evs/selected.json",
            ),
            "duplicate request",
        ),
        (("--surface", "evs", "--request", "manifest.yaml"), "no declared crafted digest"),
    ],
)
def test_selection_shape_errors_do_not_acquire_a_recorder(
    tmp_path, monkeypatch, capsys, selection, reason
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        before = saved(root)
        assert invoke(monkeypatch, root, policy, *selection) == REFUSED_EXIT
        assert reason in capsys.readouterr().err
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize(
    "limit,paths",
    [
        (Limits(logical=1, attempts=1, per_logical=1, concurrent=1), []),
        (Limits(response_bytes=1024, total_bytes=1025), [PIN_QUERY]),
        (Limits(response_bytes=1024), [PIN_QUERY, "/selected"]),
    ],
)
def test_shared_budget_refuses_without_publishing_partial_outputs(
    tmp_path, monkeypatch, capsys, limit, paths
):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415 - new recorder interface.

    original = record_selection.compile_policy

    def bounded(environment):
        compiled = original(environment)
        authorization = Authorization(
            compiled.authorization.grants,
            limit,
            compiled.authorization.policy_sha256,
            families=compiled.authorization.families,
        )
        return replace(compiled, authorization=authorization)

    monkeypatch.setattr(record_selection, "compile_policy", bounded)
    with WireReceiver([reply(release()), reply({"text": "x" * 2000})]) as receiver:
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


def test_compiled_selection_does_not_admit_an_unselected_declared_request(tmp_path, monkeypatch):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415 - new recorder interface.

    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        monkeypatch.setattr(environments, "POLICY", policy)
        monkeypatch.setattr(request_catalogue, "POLICY", root.parent / "requests.yaml")
        monkeypatch.setattr(request_catalogue, "MANIFEST", root / "manifest.yaml")
        monkeypatch.setenv(environments.VARIABLE, "local")
        selected = record_selection.preflight(root, ["evs"], ["recorded/evs/selected.json"])
        with pytest.raises(RequestPolicyError) as refused:
            selected.policy.authorization.admit(
                "GET",
                receiver.origin + "/untouched",
                (("Accept", "application/json"), ("User-Agent", PRODUCT_USER_AGENT)),
                None,
            )
        assert refused.value.reason == "authorization"
        assert receiver.contacts == 0


@pytest.mark.parametrize("mismatch", [False, True, "status"])
def test_only_samples_touching_selected_concepts_are_fetched(
    tmp_path, monkeypatch, capsys, mismatch
):
    projected = {"code": "C1", "name": "fresh"}
    sampled = projected | {"name": "different"} if mismatch is True else projected
    status = 404 if mismatch == "status" else 200
    with WireReceiver([reply(release()), reply(projected), reply(sampled, status)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["samples"] = [
            "/api/v1/concept/ncit_26.09d/C1?include=minimal",
            "/api/v1/concept/ncit_26.09d/C2?include=minimal",
        ]
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        result = invoke(
            monkeypatch,
            root,
            policy,
            "--surface",
            "evs",
            "--request",
            "recorded/evs/concepts/C1.json",
        )
        assert result == (REFUSED_EXIT if mismatch else 0), capsys.readouterr().err
        assert [request[1] for request in receiver.requests] == [
            PIN_QUERY,
            "/api/v1/concept/ncit_26.09d/C1?include=minimal",
            "/api/v1/concept/ncit_26.09d/C1?include=minimal",
        ]
        if mismatch:
            assert saved(root) == before
        else:
            assert (
                json.loads((root / "recorded/evs/concepts/C1.json").read_bytes())["response"][
                    "body"
                ]
                == projected
            )


@pytest.mark.parametrize("payload", [[], release() * 2, [{"terminology": "ncit"}], [None]])
def test_invalid_release_discovery_never_reaches_content(tmp_path, monkeypatch, capsys, payload):
    with WireReceiver([reply(payload)]) as receiver:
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
        assert [request[1] for request in receiver.requests] == [PIN_QUERY]
        assert saved(root) == before
        assert capsys.readouterr().err


def test_expected_error_status_and_masked_success_are_recorded_without_invention(
    tmp_path, monkeypatch, capsys
):
    payload = {"apiResponse": {"type": "E"}}
    with WireReceiver(
        [reply(release()), reply(payload, 404), reply(release()), reply(payload)]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["requests"][0]["status"] = 404
        manifest.write_text(yaml.safe_dump(section))
        arguments = ("--surface", "evs", "--request", "recorded/evs/selected.json")
        assert invoke(monkeypatch, root, policy, *arguments) == 0, capsys.readouterr().err
        assert (
            json.loads((root / "recorded/evs/selected.json").read_bytes())["response"]["status"]
            == HTTPStatus.NOT_FOUND
        )
        section["record"]["requests"][0]["status"] = 200
        manifest.write_text(yaml.safe_dump(section))
        assert invoke(monkeypatch, root, policy, *arguments) == 0, capsys.readouterr().err
        assert (
            json.loads((root / "recorded/evs/selected.json").read_bytes())["response"]["body"]
            == payload
        )
        assert [request[1] for request in receiver.requests] == [
            PIN_QUERY,
            "/selected",
            PIN_QUERY,
            "/selected",
        ]


def test_raw_capture_metadata_preserves_original_utf8_bytes(tmp_path, monkeypatch, capsys):
    raw = b'{ "name": "fresh", "version": "26.09d" }\r\n'
    with WireReceiver([reply(release()), reply(raw)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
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
            == 0
        ), capsys.readouterr().err
        document = json.loads((root / "recorded/evs/selected.json").read_bytes())
        assert "raw_body" in document
        assert base64.b64decode(document["raw_body"], validate=True) == raw


@pytest.mark.parametrize(
    "damage", ["missing", "malformed", "bad-derived", "duplicate", "ungranted"]
)
def test_complete_plan_damage_is_refused_before_any_contact(tmp_path, monkeypatch, capsys, damage):
    with WireReceiver([reply(release()), reply({"version": "26.09d"})]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest_path = root / "manifest.yaml"
        section = yaml.safe_load(manifest_path.read_text())
        if damage == "missing":
            (root / "recorded/evs/untouched.json").unlink()
        elif damage == "malformed":
            (root / "recorded/evs/untouched.json").write_text("not JSON")
        elif damage == "bad-derived":
            section["record"]["derived"] = [
                {
                    "fixture": "crafted/local.json",
                    "from": "recorded/evs/selected.json",
                    "path": 7,
                    "requirement": "OP-E06",
                }
            ]
        elif damage == "duplicate":
            section["record"]["requests"].append(section["record"]["requests"][0])
        else:
            requests = root.parent / "requests.yaml"
            declared = yaml.safe_load(requests.read_text())
            declared["exact"] = ["recorded/evs/untouched.json"]
            requests.write_text(yaml.safe_dump(declared))
        manifest_path.write_text(yaml.safe_dump(section))
        before = saved(root)
        chosen = ["--surface", "evs", "--request", "recorded/evs/selected.json"]
        if damage == "bad-derived":
            chosen += ["--request", "crafted/local.json"]
        assert invoke(monkeypatch, root, policy, *chosen) == REFUSED_EXIT
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before
        assert capsys.readouterr().err


def test_selected_derivation_uses_retained_source_without_refetching_it(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        source = "recorded/evs/untouched.json"
        manifest_path = root / "manifest.yaml"
        section = yaml.safe_load(manifest_path.read_text())
        section["record"]["derived"] = [
            {
                "fixture": "crafted/local.json",
                "from": source,
                "path": "/derived",
                "requirement": "OP-E06",
            }
        ]
        section["record"]["frozen"] = {source: "retained historical input; never refetch"}
        manifest_path.write_text(yaml.safe_dump(section))
        (root / "crafted").mkdir()
        before = saved(root)
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", "crafted/local.json")
            == 0
        ), capsys.readouterr().err
        assert receiver.contacts == 0 and receiver.requests == []
        after = saved(root)
        assert {name: raw for name, raw in after.items() if name != "crafted/local.json"} == before
        derived = json.loads(after["crafted/local.json"])
        assert derived["derived_from"] == source
        assert derived["response"] == json.loads(before[source])["response"]
        assert derived["request"] == {"surface": "evs", "method": "GET", "path": "/derived"}


@pytest.mark.parametrize(
    "kind",
    [
        "redirect",
        "large-error",
        "interrupted",
        "bounded-error",
        "first-redirect-status",
        "large-redirect",
        "first-error-status",
    ],
)
def test_complete_error_is_recorded_but_redirects_and_uncertified_bodies_are_refused(
    tmp_path, monkeypatch, capsys, kind
):
    responses = {
        "redirect": reply(
            b'{"version":"26.09d"}', 302, "Location: http://127.0.0.1:9/forbidden\r\n"
        ),
        "large-error": reply(b"{}" + b" " * (ERROR_BYTES - 2), 404),
        "interrupted": (
            b"HTTP/1.1 404 Test\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n{}"
        ),
        "bounded-error": reply(b"{}" + b" " * (ERROR_BYTES - 3), 404),
        "first-redirect-status": reply(b"{}", 300),
        "large-redirect": reply(b"{}" + b" " * (ERROR_BYTES - 2), 300),
        "first-error-status": reply(b"{}", 400),
    }
    status = {"redirect": 302, "first-redirect-status": 300, "large-redirect": 300}
    status |= {"first-error-status": 400}
    recorded = kind in {"bounded-error", "first-error-status"}
    with WireReceiver([reply(release()), responses[kind]]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["requests"][0]["status"] = status.get(kind, 404)
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        result = invoke(
            monkeypatch, root, policy, "--surface", "evs", "--request", "recorded/evs/selected.json"
        )
        assert result == (0 if recorded else REFUSED_EXIT)
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]
        if recorded:
            document = json.loads((root / "recorded/evs/selected.json").read_bytes())
            assert document["response"]["body"] == {}
            size = ERROR_BYTES - 1 if kind == "bounded-error" else 2
            assert len(base64.b64decode(document["raw_body"], validate=True)) == size
            assert capsys.readouterr().err == ""
        else:
            redirect = kind in {"redirect", "first-redirect-status"}
            reason = "redirects are refused" if redirect else "response is incomplete"
            assert capsys.readouterr().err == f"Recording failed: recording {reason}.\n"
            assert saved(root) == before


@pytest.mark.parametrize(
    "name",
    [
        "absolute",
        "crafted/../local.json",
        "crafted/./local.json",
        "crafted//local.json",
        "crafted\\local.json",
        "crafted/local.txt",
    ],
)
def test_invalid_selected_output_paths_refuse_without_contact_or_outside_writes(
    tmp_path, monkeypatch, capsys, name
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        outside = tmp_path / "outside.json"
        outside.write_bytes(b"retained outside evidence")
        name = str(outside) if name == "absolute" else name
        local_recipe(root, fixture=name)
        before = saved(root)
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", name) == REFUSED_EXIT
        )
        assert capsys.readouterr().err == "Recording failed: invalid recording output path.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before and outside.read_bytes() == b"retained outside evidence"


@pytest.mark.parametrize("kind", ["output", "parent", "unrelated-input"])
def test_symlinks_inside_the_fixture_root_are_refused_without_contact(
    tmp_path, monkeypatch, capsys, kind
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        row = local_recipe(root)
        target = root / "recorded/evs/untouched.json"
        link = root / "unrelated.txt"
        reason = "recording input cannot be a symlink"
        if kind == "output":
            (root / "crafted").mkdir()
            link = root / row["fixture"]
            reason = "invalid recording output path"
        elif kind == "parent":
            target = root / "retained"
            target.mkdir()
            link = root / "crafted"
            reason = "invalid recording output path"
        link.symlink_to(target)
        before = saved(root)
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", row["fixture"])
            == REFUSED_EXIT
        )
        assert capsys.readouterr().err == f"Recording failed: {reason}.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before and link.is_symlink() and link.readlink() == target


def test_a_staged_output_replaced_by_a_symlink_during_fetch_is_not_published(
    tmp_path, monkeypatch, capsys
):
    # The input snapshot is already validated when this independent filesystem editor acts.
    # Refusal must come from output-path validation, not a later duplicate-fixture failure.
    copied_roots = []
    copy = shutil.copytree

    def copied(source, destination, *arguments, **options):
        if not copied_roots:
            copied_roots.append(Path(destination))
        return copy(source, destination, *arguments, **options)

    def external_edit(handler):
        stage = copied_roots[0]
        target = stage / "held-target.bin"
        target.write_bytes(b"retained staging target")
        output = stage / "recorded/evs/selected.json"
        output.unlink()
        output.symlink_to(target)
        handler.wfile.write(reply({"version": "26.09d", "name": "fresh"}))

    monkeypatch.setattr(shutil, "copytree", copied)
    with WireReceiver([reply(release()), external_edit]) as receiver:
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
        assert capsys.readouterr().err == "Recording failed: invalid recording output path.\n"
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]
        assert saved(root) == before
        assert not (tmp_path / "fixtures.recording.lock").exists()


@pytest.mark.parametrize(
    "limit,allowed",
    [
        (Limits(logical=1, attempts=4, per_logical=3, concurrent=1), False),
        (Limits(logical=2, attempts=3, per_logical=3, concurrent=1), False),
        (Limits(logical=2, attempts=4, per_logical=3, concurrent=1), True),
    ],
)
def test_plan_logical_and_attempt_budgets_are_independent_and_exact_boundary_is_allowed(
    tmp_path, monkeypatch, capsys, limit, allowed
):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415

    original = record_selection.compile_policy

    def bounded(environment):
        compiled = original(environment)
        return replace(
            compiled,
            authorization=Authorization(
                compiled.authorization.grants,
                limit,
                compiled.authorization.policy_sha256,
                families=compiled.authorization.families,
            ),
        )

    monkeypatch.setattr(record_selection, "compile_policy", bounded)
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        before = saved(root)
        result = invoke(
            monkeypatch, root, policy, "--surface", "evs", "--request", "recorded/evs/selected.json"
        )
        assert result == (0 if allowed else REFUSED_EXIT)
        if allowed:
            assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]
            assert json.loads((root / "recorded/evs/selected.json").read_bytes())["response"][
                "body"
            ] == {
                "version": "26.09d",
                "name": "fresh",
            }
            assert capsys.readouterr().err == ""
        else:
            assert receiver.contacts == 0 and receiver.requests == []
            assert saved(root) == before
            assert (
                capsys.readouterr().err
                == "Recording failed: selected plan exceeds shared request budget.\n"
            )


@pytest.mark.parametrize(
    "body,allowed",
    [
        ({"version": "26.09d", "name": "held"}, True),
        ({"version": "26.10d", "name": "held"}, False),
        ({"name": "held"}, True),
        (None, True),
        ("literal held text", True),
    ],
)
def test_held_derivation_checks_its_pin_without_inventing_an_omitted_version(
    tmp_path, monkeypatch, capsys, body, allowed
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        row = local_recipe(root)
        source_path = root / row["from"]
        source = json.loads(source_path.read_bytes())
        source["response"]["body"] = body
        source_path.write_text(json.dumps(source))
        before = saved(root)
        result = invoke(monkeypatch, root, policy, "--surface", "evs", "--request", row["fixture"])
        assert result == (0 if allowed else REFUSED_EXIT)
        assert receiver.contacts == 0 and receiver.requests == []
        if allowed:
            derived = json.loads((root / row["fixture"]).read_bytes())
            assert derived["response"] == source["response"]
            assert derived["derived_from"] == row["from"]
            assert {
                name: raw for name, raw in saved(root).items() if name != row["fixture"]
            } == before
            assert capsys.readouterr().err == ""
        else:
            assert saved(root) == before
            assert (
                capsys.readouterr().err
                == "Recording failed: derived source differs from release pin.\n"
            )


@pytest.mark.parametrize(
    "raw,content_type,body",
    [
        (b"", None, None),
        (b'{"version":"26.09d"}', None, {"version": "26.09d"}),
        (b'{"version":"26.09d"}', "text/plain", {"version": "26.09d"}),
        (b"literal response", None, "literal response"),
        (b"literal response", "text/plain", "literal response"),
    ],
)
def test_empty_or_non_json_typed_capture_keeps_the_actual_body_and_raw_bytes(
    tmp_path, monkeypatch, capsys, raw, content_type, body
):
    header = f"Content-Type: {content_type}\r\n" if content_type else ""
    response = f"HTTP/1.1 200 Test\r\nContent-Length: {len(raw)}\r\n{header}\r\n".encode() + raw
    with WireReceiver([reply(release()), response]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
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
            == 0
        ), capsys.readouterr().err
        document = json.loads((root / "recorded/evs/selected.json").read_bytes())
        assert document["response"]["body"] == body
        assert base64.b64decode(document["raw_body"], validate=True) == raw
        assert document["response"]["headers"] == (
            {"content-type": content_type} if content_type else {}
        )
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]


def test_invalid_utf8_capture_is_refused_without_printing_its_bytes_or_publishing(
    tmp_path, monkeypatch, capsys
):
    report = observe_recorder(monkeypatch)
    with WireReceiver([reply(release()), reply(b"\xffprivate-invalid-body")]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        before = saved(root)
        status = invoke(
            monkeypatch, root, policy, "--surface", "evs", "--request", "recorded/evs/selected.json"
        )
        stderr = capsys.readouterr().err
        assert status == REFUSED_EXIT, report(receiver, stderr)
        # Compare exactly, but do not let assert rewriting print unapproved stderr.
        expected_stderr = stderr == "Recording failed: recording I/O or decoding failed.\n"
        assert expected_stderr, report(receiver, stderr)
        assert saved(root) == before
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]


def test_external_input_edit_during_fetch_blocks_publication_without_resetting_the_editor(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "fixtures"
    root.mkdir()
    changed = b"the external editor owns these bytes"

    def external_edit(handler):
        (root / "recorded/evs/untouched.json").write_bytes(changed)
        handler.wfile.write(reply({"version": "26.09d", "name": "fresh"}))

    with WireReceiver([reply(release()), external_edit]) as receiver:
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
        assert (
            capsys.readouterr().err
            == "Recording failed: recording inputs changed before publication.\n"
        )
        assert saved(root) == before | {"recorded/evs/untouched.json": changed}
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]


def test_changed_staging_copy_cannot_supply_a_different_held_derivation(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "fixtures"
    root.mkdir()
    copy = shutil.copytree

    def edited_copy(source, destination, *arguments, **options):
        result = copy(source, destination, *arguments, **options)
        if Path(source) == root:
            path = Path(destination) / "recorded/evs/untouched.json"
            document = json.loads(path.read_bytes())
            document["response"]["body"]["name"] = "different staged value"
            path.write_text(json.dumps(document))
        return result

    with WireReceiver() as receiver:
        policy = inputs(root, receiver.origin)
        row = local_recipe(root)
        before = saved(root)
        monkeypatch.setattr(shutil, "copytree", edited_copy)
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", row["fixture"])
            == REFUSED_EXIT
        )
        assert (
            capsys.readouterr().err == "Recording failed: recording inputs changed while staging.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize(
    "retained", ["complete", "partial", "not-found", "wrong-release", "mismatch"]
)
def test_batch_sample_uses_sufficient_current_retained_inputs_and_omits_known_absence(
    tmp_path, monkeypatch, capsys, retained
):
    projected = {"code": "C1", "name": "fresh", "synonyms": []}
    second = {"code": "C2", "name": "two", "synonyms": []}
    sampled = [projected] if retained == "not-found" else [second, projected]
    if retained == "mismatch":
        sampled = [second | {"name": "wrong sample label"}, projected]
    with WireReceiver([reply(release()), reply(projected), reply(sampled)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["evs"]["concepts"]["include"]["summary"] = ["synonyms"]
        section["record"]["concepts"] = {"summary": ["C1"], "minimal": ["C2"]}
        sample = "/api/v1/concept/ncit_26.09d?list=C1,C2&include=summary"
        section["record"]["samples"] = [sample]
        manifest.write_text(yaml.safe_dump(section))
        declaration_path = root.parent / "requests.yaml"
        declaration = yaml.safe_load(declaration_path.read_text())
        declaration["includes"] = ["minimal", "summary"]
        declaration_path.write_text(yaml.safe_dump(declaration))
        source = json.loads((root / "recorded/evs/concepts/C1.json").read_bytes())
        variants = {
            "complete": ("ncit_26.09d", "summary", 200, second),
            "partial": ("ncit_26.09d", "minimal", 200, {"code": "C2", "name": "two"}),
            "not-found": ("ncit_26.09d", "minimal", 404, {"message": "not found"}),
            "wrong-release": ("ncit_26.08e", "summary", 200, second),
            "mismatch": ("ncit_26.09d", "summary", 200, second),
        }
        terminology, include, status, body = variants[retained]
        source["request"]["path"] = f"/api/v1/concept/{terminology}/C2"
        source["request"]["params"] = {"include": [include]}
        source["response"] = {"status": status, "body": body}
        (root / "recorded/evs/concepts/C2.json").write_text(json.dumps(source))
        before = saved(root)
        allowed = retained in ("complete", "not-found")
        result = invoke(
            monkeypatch,
            root,
            policy,
            "--surface",
            "evs",
            "--request",
            "recorded/evs/concepts/C1.json",
        )
        assert result == (0 if allowed else REFUSED_EXIT), capsys.readouterr().err
        if allowed:
            assert [request[1] for request in receiver.requests] == [
                PIN_QUERY,
                "/api/v1/concept/ncit_26.09d/C1?include=summary",
                "/api/v1/concept/ncit_26.09d?list=C1%2CC2&include=summary",
            ]
            assert (
                json.loads((root / "recorded/evs/concepts/C1.json").read_bytes())["response"][
                    "body"
                ]
                == projected
            )
            assert (root / "recorded/evs/concepts/C2.json").read_bytes() == before[
                "recorded/evs/concepts/C2.json"
            ]
        else:
            paths = (
                [
                    PIN_QUERY,
                    "/api/v1/concept/ncit_26.09d/C1?include=summary",
                    "/api/v1/concept/ncit_26.09d?list=C1%2CC2&include=summary",
                ]
                if retained == "mismatch"
                else []
            )
            assert [request[1] for request in receiver.requests] == paths
            assert saved(root) == before


@pytest.mark.parametrize("damage", ["duplicate", "body", "form", "mapping", "missing-release"])
def test_recording_plan_is_validated_independently_of_its_reviewed_request_catalogue(
    tmp_path, monkeypatch, capsys, damage
):
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        reviewed = tmp_path / "reviewed-manifest.yaml"
        reviewed.write_bytes(manifest.read_bytes())
        section = yaml.safe_load(manifest.read_text())
        if damage == "duplicate":
            section["record"]["requests"].append(dict(section["record"]["requests"][0]))
        elif damage == "mapping":
            section["record"][1] = "unsupported mapping key"
        elif damage == "missing-release":
            del section["evs"]["release"]
        else:
            section["record"]["requests"][0][damage] = (
                False if damage == "body" else {"query": "not granted"}
            )
        manifest.write_text(yaml.safe_dump(section))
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
                reviewed_manifest=reviewed,
            )
            == REFUSED_EXIT
        )
        expected = {
            "duplicate": "Recording failed: duplicate recording declaration.\n",
            "body": "Recording failed: Controlled upstream request refused..\n",
            "form": "Recording failed: Controlled upstream request refused..\n",
            "mapping": "Recording failed: invalid recording input mapping.\n",
            "missing-release": "Recording failed: invalid fixture recording manifest.\n",
        }
        assert capsys.readouterr().err == expected[damage]
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize("rules", ["missing", "unknown-include"])
def test_reviewed_sample_permission_cannot_replace_the_recording_sets_composition_rules(
    tmp_path, monkeypatch, capsys, rules
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        reviewed = tmp_path / "reviewed-manifest.yaml"
        approved = yaml.safe_load(manifest.read_text())
        approved["evs"]["concepts"]["include"]["summary"] = ["synonyms"]
        reviewed.write_text(yaml.safe_dump(approved))
        declaration_path = root.parent / "requests.yaml"
        declaration = yaml.safe_load(declaration_path.read_text())
        declaration["includes"] = ["minimal", "summary"]
        declaration_path.write_text(yaml.safe_dump(declaration))
        include = "minimal" if rules == "missing" else "summary"
        section["record"]["samples"] = [f"/api/v1/concept/ncit_26.09d/C1?include={include}"]
        if rules == "missing":
            del section["evs"]["concepts"]
            (root / "recorded/evs/concepts/C1.json").unlink()
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        assert (
            invoke(
                monkeypatch,
                root,
                policy,
                "--surface",
                "evs",
                "--request",
                "recorded/evs/concepts/C1.json",
                reviewed_manifest=reviewed,
            )
            == REFUSED_EXIT
        )
        reasons = {
            "missing": "concept samples require composition rules",
            "unknown-include": "concept sample has missing or insufficient retained inputs",
        }
        assert capsys.readouterr().err == f"Recording failed: {reasons[rules]}.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize("concept_path", [False, True])
def test_generic_recording_without_composition_rules_keeps_unselected_samples_uncontacted(
    tmp_path, monkeypatch, capsys, concept_path
):
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        reviewed = tmp_path / "reviewed-manifest.yaml"
        reviewed.write_bytes(manifest.read_bytes())
        section = yaml.safe_load(manifest.read_text())
        del section["evs"]["concepts"]
        section["record"]["concepts"] = {}
        target = "/selected"
        if concept_path:
            target = "/api/v1/concept/ncit_26.09d/C1?include=minimal"
            section["record"]["requests"][0]["path"] = target
            section["record"]["samples"] = [target]
            path = root / "recorded/evs/selected.json"
            document = json.loads(path.read_bytes())
            document["request"].update(
                path="/api/v1/concept/ncit_26.09d/C1", params={"include": ["minimal"]}
            )
            path.write_text(json.dumps(document))
        manifest.write_text(yaml.safe_dump(section))
        (root / "recorded/evs/concepts/C1.json").unlink()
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
                reviewed_manifest=reviewed,
            )
            == 0
        ), capsys.readouterr().err
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, target]
        after = saved(root)
        assert json.loads(after["recorded/evs/selected.json"])["response"]["body"] == {
            "version": "26.09d",
            "name": "fresh",
        }
        assert {
            name: raw for name, raw in after.items() if name != "recorded/evs/selected.json"
        } == {name: raw for name, raw in before.items() if name != "recorded/evs/selected.json"}


def test_recorder_refuses_a_provider_that_bypasses_atomic_transport_entry(tmp_path, monkeypatch):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415

    class NonAtomicProvider:
        def __init__(self, _run):
            pass

        @contextmanager
        def request(self, _request):
            class Response:
                def exchange(self, *, on_start, **_bounds):
                    on_start()
                    return Exchange(
                        200, {"content-type": "application/json"}, b'{"version":"26.09d"}'
                    )

            yield Response()

    with WireReceiver([reply(release())]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        before = saved(root)
        monkeypatch.setattr(record_selection, "ControlledHttpPolicy", NonAtomicProvider)
        with pytest.raises(RuntimeError, match="Recorder transport requires atomic entry"):
            invoke(
                monkeypatch,
                root,
                policy,
                "--surface",
                "evs",
                "--request",
                "recorded/evs/selected.json",
            )
        assert saved(root) == before
        assert [request[1] for request in receiver.requests] == [PIN_QUERY]
        assert not (tmp_path / "fixtures.recording.lock").exists()


def test_environment_selection_without_a_live_environment_refuses_before_contact(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        inputs(root, receiver.origin)
        before = saved(root)
        monkeypatch.setattr(environments, "selection", lambda _mode: None)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "acceptance-record",
                "--fixtures",
                str(root),
                "--surface",
                "evs",
                "--request",
                "recorded/evs/selected.json",
            ],
        )
        assert record.main() == REFUSED_EXIT
        assert (
            capsys.readouterr().err == "Recording failed: explicit live environment is required.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_manifest_digest_output_alone_is_not_a_recording_selection(tmp_path, monkeypatch, capsys):
    from nci_sip_acceptance import craft  # noqa: PLC0415

    monkeypatch.setattr(craft, "craft", lambda _root: {})
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["crafted"] = craft.digest({})
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", "manifest.yaml")
            == REFUSED_EXIT
        )
        assert (
            capsys.readouterr().err
            == "Recording failed: request selection must include a fixture.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_undeclared_retained_recording_refuses_the_complete_plan_before_contact(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        source = json.loads((root / "recorded/evs/untouched.json").read_bytes())
        source["request"]["path"] = "/leftover"
        (root / "recorded/evs/leftover.json").write_text(json.dumps(source))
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
        assert capsys.readouterr().err == "Recording failed: leftover recording files.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize("select_derivation", [False, True])
def test_selected_source_updates_its_selected_derivation_only_and_reports_exact_outputs(
    tmp_path, monkeypatch, capsys, select_derivation
):
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        source_name = {True: "recorded/evs/selected.json", False: "recorded/evs/untouched.json"}[
            select_derivation
        ]
        row = local_recipe(root, **{"from": source_name})
        source = json.loads((root / source_name).read_bytes())
        (root / "crafted").mkdir()
        (root / row["fixture"]).write_text(
            json.dumps(
                {
                    "kind": "crafted",
                    "requirement": "OP-E06",
                    "derived_from": source_name,
                    "request": {"surface": "evs", "method": "GET", "path": "/derived"},
                    "response": source["response"],
                }
            )
        )
        before = saved(root)
        selection = ["--surface", "evs", "--request", "recorded/evs/selected.json"]
        changed = ["recorded/evs/selected.json"]
        if select_derivation:
            selection += ["--request", row["fixture"]]
            changed += [row["fixture"]]
        assert invoke(monkeypatch, root, policy, *selection) == 0, capsys.readouterr().err
        observed = capsys.readouterr()
        assert (observed.out, observed.err) == (
            f"Selected outputs changed: {', '.join(changed)}\n",
            "",
        )
        after = saved(root)
        assert {name: raw for name, raw in after.items() if name not in changed} == {
            name: raw for name, raw in before.items() if name not in changed
        }
        if select_derivation:
            derived = json.loads(after[row["fixture"]])
            assert derived["response"] == json.loads(after[source_name])["response"]
            assert derived["derived_from"] == source_name
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]


@pytest.mark.parametrize("damage", ["missing-grant", "unplanned-manifest"])
def test_execution_refuses_an_inconsistent_plan_instead_of_silently_ignoring_its_outputs(
    tmp_path, monkeypatch, capsys, damage
):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415

    execute = record_selection.execute

    def inconsistent(selected):
        plan = (
            replace(selected, grants=())
            if damage == "missing-grant"
            else replace(selected, outputs=(*selected.outputs, "manifest.yaml"))
        )
        return execute(plan)

    monkeypatch.setattr(record_selection, "execute", inconsistent)
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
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
        observed = capsys.readouterr()
        assert observed.out == "" and observed.err.startswith("Recording failed: ")
        assert saved(root) == before
        assert [request[1] for request in receiver.requests] == (
            [] if damage == "missing-grant" else [PIN_QUERY, "/selected"]
        )
        assert not (tmp_path / "fixtures.recording.lock").exists()


def test_preflight_plan_outputs_and_held_input_bytes_cannot_be_mutated_by_its_caller(
    tmp_path, monkeypatch, capsys
):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415

    execute = record_selection.execute

    def inspect_plan(selected):
        with pytest.raises(FrozenInstanceError):
            selected.outputs = (*selected.outputs, "manifest.yaml")
        with pytest.raises(TypeError):
            selected.inputs["manifest.yaml"] = b"{}"
        return execute(selected)

    monkeypatch.setattr(record_selection, "execute", inspect_plan)
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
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
            == 0
        ), capsys.readouterr().err
        after = saved(root)
        assert json.loads(after["recorded/evs/selected.json"])["response"]["body"] == {
            "version": "26.09d",
            "name": "fresh",
        }
        assert {
            name: raw for name, raw in after.items() if name != "recorded/evs/selected.json"
        } == {name: raw for name, raw in before.items() if name != "recorded/evs/selected.json"}
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]


def test_retained_source_with_an_unknown_surface_refuses_its_derivation_before_contact(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        row = local_recipe(root)
        path = root / row["from"]
        source = json.loads(path.read_bytes())
        source["request"]["surface"] = "unknown-source"
        path.write_text(json.dumps(source))
        before = saved(root)
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", row["fixture"])
            == REFUSED_EXIT
        )
        assert capsys.readouterr().err == "Recording failed: unknown retained source surface.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_a_request_outside_the_selected_surface_refuses_before_its_origin_can_be_contacted(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        reviewed = tmp_path / "reviewed-manifest.yaml"
        reviewed.write_bytes(manifest.read_bytes())
        section = yaml.safe_load(manifest.read_text())
        section["record"]["requests"][0]["surface"] = "cadsr"
        manifest.write_text(yaml.safe_dump(section))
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
                reviewed_manifest=reviewed,
            )
            == REFUSED_EXIT
        )
        assert (
            capsys.readouterr().err == "Recording failed: request is outside surface selection.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_missing_environment_origin_refuses_even_when_the_compiler_returns_stale_grants(
    tmp_path, monkeypatch, capsys
):
    from nci_sip_acceptance import record_selection  # noqa: PLC0415

    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        row = local_recipe(root)
        monkeypatch.setattr(environments, "POLICY", policy)
        monkeypatch.setattr(request_catalogue, "POLICY", root.parent / "requests.yaml")
        monkeypatch.setattr(request_catalogue, "MANIFEST", root / "manifest.yaml")
        monkeypatch.setenv(environments.VARIABLE, "local")
        current = environments.selection("live")
        assert current is not None
        compiled = record_selection.compile_policy(current)
        monkeypatch.setattr(record_selection, "compile_policy", lambda _environment: compiled)
        origins = dict.fromkeys(environments.SURFACES)
        origins["cadsr"] = receiver.origin
        policy.write_text(yaml.safe_dump({"allowed": origins, "environments": {"local": origins}}))
        before = saved(root)
        assert (
            invoke(monkeypatch, root, policy, "--surface", "cadsr", "--request", row["fixture"])
            == REFUSED_EXIT
        )
        assert capsys.readouterr().err == "Recording failed: forbidden request surface.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_composition_rules_lost_after_fetch_refuse_before_spending_the_sample_contact(
    tmp_path, monkeypatch, capsys
):
    from nci_sip_acceptance import fixture_server  # noqa: PLC0415

    loaded = fixture_server.load_fixtures
    lost = {"after_fetch": False}
    projected = {"code": "C1", "name": "fresh"}

    def without_rules(directory):
        fixtures = loaded(directory)
        if lost["after_fetch"]:
            return replace(fixtures, rules=None)
        return fixtures

    def received(handler):
        lost["after_fetch"] = True
        handler.wfile.write(reply(projected))

    monkeypatch.setattr(fixture_server, "load_fixtures", without_rules)
    with WireReceiver([reply(release()), received]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["samples"] = ["/api/v1/concept/ncit_26.09d/C1?include=minimal"]
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        assert (
            invoke(
                monkeypatch,
                root,
                policy,
                "--surface",
                "evs",
                "--request",
                "recorded/evs/concepts/C1.json",
            )
            == REFUSED_EXIT
        )
        assert (
            capsys.readouterr().err
            == "Recording failed: concept sample has no composition rules.\n"
        )
        assert [request[1] for request in receiver.requests] == [
            PIN_QUERY,
            "/api/v1/concept/ncit_26.09d/C1?include=minimal",
        ]
        assert saved(root) == before


@pytest.mark.parametrize("kind", ["service-metadata", "release-discovery"])
def test_non_ncit_item_versions_and_discovery_listing_versions_are_not_content_pin_mismatches(
    tmp_path, monkeypatch, capsys, kind
):
    cases = {
        "service-metadata": (
            "evs-fhir",
            "recorded/evs-fhir/service-metadata.json",
            "/metadata",
            {"resourceType": "CapabilityStatement", "software": {"version": "4.0"}},
        ),
        "release-discovery": (
            "evs",
            "recorded/evs/terminologies.json",
            "/api/v1/metadata/terminologies?terminology=ncit",
            release() + release("26.08e"),
        ),
    }
    surface, name, target, body = cases[kind]
    with WireReceiver([reply(release()), reply(body)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["requests"][0].update(fixture=name, surface=surface, path=target)
        manifest.write_text(yaml.safe_dump(section))
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        (root / "recorded/evs/selected.json").rename(destination)
        source = json.loads(destination.read_bytes())
        path, params = record._split(target)
        source["request"] = {"surface": surface, "method": "GET", "path": path, "params": params}
        source["response"]["body"] = body
        destination.write_text(json.dumps(source))
        declaration_path = root.parent / "requests.yaml"
        declaration = yaml.safe_load(declaration_path.read_text())
        declaration["exact"] = [name, "recorded/evs/untouched.json"]
        declaration_path.write_text(yaml.safe_dump(declaration))
        managed = yaml.safe_load(policy.read_text())
        managed["allowed"][surface] = receiver.origin
        managed["environments"]["local"][surface] = receiver.origin
        policy.write_text(yaml.safe_dump(managed))
        before = saved(root)
        assert invoke(monkeypatch, root, policy, "--surface", surface, "--request", name) == 0, (
            capsys.readouterr().err
        )
        after = saved(root)
        assert json.loads(after[name])["response"]["body"] == body
        assert {key: raw for key, raw in after.items() if key != name} == {
            key: raw for key, raw in before.items() if key != name
        }
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, target]


@pytest.mark.parametrize(
    "relation", [[{"name": "second"}, {"name": "first"}], ["second", "first"], ["code"], None]
)
def test_relation_samples_preserve_non_code_rows_without_sorting_or_replacing_them(
    tmp_path, monkeypatch, capsys, relation
):
    report = observe_recorder(monkeypatch)
    projected = {"code": "C1", "name": "fresh", "children": relation}
    with WireReceiver([reply(release()), reply(projected), reply(relation)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["evs"]["concepts"]["include"]["minimal"] = ["children"]
        section["record"]["samples"] = ["/api/v1/concept/ncit_26.09d/C1/children"]
        manifest.write_text(yaml.safe_dump(section))
        status = invoke(
            monkeypatch,
            root,
            policy,
            "--surface",
            "evs",
            "--request",
            "recorded/evs/concepts/C1.json",
        )
        assert status == 0, report(receiver, capsys.readouterr().err)
        assert (
            json.loads((root / "recorded/evs/concepts/C1.json").read_bytes())["response"]["body"]
            == projected
        )
        assert [request[1] for request in receiver.requests] == [
            PIN_QUERY,
            "/api/v1/concept/ncit_26.09d/C1?include=minimal",
            "/api/v1/concept/ncit_26.09d/C1/children",
        ]


def test_large_complete_success_is_not_mistaken_for_an_error_prefix_cap(
    tmp_path, monkeypatch, capsys
):
    payload = {"version": "26.09d", "name": "é" * ERROR_BYTES}
    with WireReceiver([reply(release()), reply(payload)]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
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
            == 0
        ), capsys.readouterr().err
        raw = (root / "recorded/evs/selected.json").read_bytes()
        assert b"\xc3\xa9" in raw
        assert json.loads(raw)["response"]["body"] == payload
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]


def test_local_derivation_preserves_declared_method_form_headers_and_ignored_parameters(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        row = local_recipe(
            root,
            method="POST",
            headers={"Accept": "application/json"},
            form={"query": "fixed query"},
            ignored={"unknown": "recorded as ignored"},
        )
        assert (
            invoke(monkeypatch, root, policy, "--surface", "evs", "--request", row["fixture"]) == 0
        ), capsys.readouterr().err
        request = json.loads((root / row["fixture"]).read_bytes())["request"]
        assert request == {
            "surface": "evs",
            "method": "POST",
            "path": "/derived",
            "headers": {"Accept": "application/json"},
            "form": {"query": "fixed query"},
            "ignored": {"unknown": "recorded as ignored"},
        }
        assert receiver.contacts == 0 and receiver.requests == []


@pytest.mark.parametrize(
    "relation,sample,allowed", [("literal relation", "literal relation", True), ({}, [], False)]
)
def test_untyped_relation_samples_compare_literal_text_and_empty_container_shapes(
    tmp_path, monkeypatch, capsys, relation, sample, allowed
):
    projected = {"code": "C1", "name": "fresh", "children": relation}
    raw = sample.encode() if isinstance(sample, str) else json.dumps(sample).encode()
    response = (
        f"HTTP/1.1 200 Test\r\nContent-Type: text/plain\r\nContent-Length: {len(raw)}\r\n\r\n"
    ).encode() + raw
    with WireReceiver([reply(release()), reply(projected), response]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["evs"]["concepts"]["include"]["minimal"] = ["children"]
        section["record"]["samples"] = ["/api/v1/concept/ncit_26.09d/C1/children"]
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        result = invoke(
            monkeypatch,
            root,
            policy,
            "--surface",
            "evs",
            "--request",
            "recorded/evs/concepts/C1.json",
        )
        assert result == (0 if allowed else REFUSED_EXIT), capsys.readouterr().err
        if allowed:
            assert (
                json.loads((root / "recorded/evs/concepts/C1.json").read_bytes())["response"][
                    "body"
                ]
                == projected
            )
        else:
            assert saved(root) == before
            assert (
                capsys.readouterr().err
                == "Recording failed: concept sample differs from recordings.\n"
            )


@pytest.mark.parametrize("field", ["fixture", "from", "path", "requirement"])
def test_unselected_derivation_metadata_is_checked_before_an_independent_recording(
    tmp_path, monkeypatch, capsys, field
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        local_recipe(root, **{field: 7})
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
        assert capsys.readouterr().err == "Recording failed: invalid recording input text.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize("field", ["release", "fixture", "surface"])
def test_reviewed_catalogue_does_not_skip_recording_manifest_text_validation(
    tmp_path, monkeypatch, capsys, field
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        reviewed = tmp_path / "reviewed-manifest.yaml"
        reviewed.write_bytes(manifest.read_bytes())
        section = yaml.safe_load(manifest.read_text())
        if field == "release":
            section["evs"][field] = 7
        else:
            section["record"]["requests"][1][field] = 7
        manifest.write_text(yaml.safe_dump(section))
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
                reviewed_manifest=reviewed,
            )
            == REFUSED_EXIT
        )
        assert capsys.readouterr().err == "Recording failed: invalid recording input text.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_wrong_held_pin_in_a_selected_local_output_stops_other_selected_network_requests(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        row = local_recipe(root)
        source = root / row["from"]
        document = json.loads(source.read_bytes())
        document["response"]["body"]["version"] = "26.08e"
        source.write_text(json.dumps(document))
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
                "--request",
                row["fixture"],
            )
            == REFUSED_EXIT
        )
        assert (
            capsys.readouterr().err
            == "Recording failed: derived source differs from release pin.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_recording_can_publish_a_selected_new_fixture_below_new_parent_directories(
    tmp_path, monkeypatch, capsys
):
    name = "recorded/evs/new/deep/selected.json"
    with WireReceiver(
        [reply(release()), reply({"version": "26.09d", "name": "fresh"})]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        (root / "recorded/evs/selected.json").unlink()
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["requests"][0]["fixture"] = name
        manifest.write_text(yaml.safe_dump(section))
        declaration_path = root.parent / "requests.yaml"
        declaration = yaml.safe_load(declaration_path.read_text())
        declaration["exact"] = [name, "recorded/evs/untouched.json"]
        declaration_path.write_text(yaml.safe_dump(declaration))
        before = saved(root)
        assert invoke(monkeypatch, root, policy, "--surface", "evs", "--request", name) == 0, (
            capsys.readouterr().err
        )
        after = saved(root)
        assert json.loads(after[name])["response"]["body"] == {"version": "26.09d", "name": "fresh"}
        assert {key: raw for key, raw in after.items() if key != name} == before


def test_credentialed_environment_cannot_record_anonymous_public_evidence(
    tmp_path, monkeypatch, capsys
):
    selection = environments.selection

    def credentialed(mode):
        selected = selection(mode)
        assert selected is not None
        return replace(selected, credentials={"NCI_SIP_EVS_LICENSE_KEY": "synthetic-private-key"})

    monkeypatch.setattr(environments, "selection", credentialed)
    with WireReceiver() as receiver:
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
        assert (
            capsys.readouterr().err
            == "Recording failed: recording requires anonymous public requests.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize("field", ["headers", "form", "ignored"])
def test_invalid_metadata_of_a_derivation_from_a_selected_source_is_refused_before_fetch(
    tmp_path, monkeypatch, capsys, field
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        row = local_recipe(root, **{"from": "recorded/evs/selected.json", field: {"key": 7}})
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
                "--request",
                row["fixture"],
            )
            == REFUSED_EXIT
        )
        assert capsys.readouterr().err == "Recording failed: invalid recording input text.\n"
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


def test_a_stale_crafted_digest_is_refused_before_any_selected_fetch(tmp_path, monkeypatch, capsys):
    from nci_sip_acceptance import craft  # noqa: PLC0415

    monkeypatch.setattr(craft, "craft", lambda _root: {})
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["crafted"] = "sha256:" + "0" * 64
        manifest.write_text(yaml.safe_dump(section))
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
        assert (
            capsys.readouterr().err
            == "Recording failed: affected crafted digest requires explicit "
            "manifest.yaml output selection.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before


@pytest.mark.parametrize("kind", ["unknown-selected-include", "selected-not-found"])
def test_selected_concept_coverage_and_absence_are_checked_before_sample_publication(
    tmp_path, monkeypatch, capsys, kind
):
    with WireReceiver(
        [reply(release()), reply({"message": "not found"}, 404), reply([])]
    ) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        reviewed = tmp_path / "reviewed-manifest.yaml"
        approved = yaml.safe_load(manifest.read_text())
        approved["evs"]["concepts"]["include"]["summary"] = ["synonyms"]
        reviewed.write_text(yaml.safe_dump(approved))
        declaration_path = root.parent / "requests.yaml"
        declaration = yaml.safe_load(declaration_path.read_text())
        declaration["includes"] = ["minimal", "summary"]
        declaration_path.write_text(yaml.safe_dump(declaration))
        sample = "/api/v1/concept/ncit_26.09d/C1?include=minimal"
        section["record"]["samples"] = [sample]
        if kind == "unknown-selected-include":
            section["record"]["concepts"] = {"summary": ["C1"]}
        else:
            section["record"]["concepts"] = {}
            section["record"]["requests"].append(
                {
                    "fixture": "recorded/evs/concepts/C1.json",
                    "surface": "evs",
                    "path": "/api/v1/concept/ncit_26.09d/C1?include=minimal",
                    "status": 404,
                }
            )
            sample = "/api/v1/concept/ncit_26.09d/C1/children"
            section["record"]["samples"] = [sample]
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        assert (
            invoke(
                monkeypatch,
                root,
                policy,
                "--surface",
                "evs",
                "--request",
                "recorded/evs/concepts/C1.json",
                reviewed_manifest=reviewed,
            )
            == REFUSED_EXIT
        )
        reasons = {
            "unknown-selected-include": (
                "concept sample has missing or insufficient retained inputs"
            ),
            "selected-not-found": "concept sample cannot be composed",
        }
        assert capsys.readouterr().err == f"Recording failed: {reasons[kind]}.\n"
        assert saved(root) == before
        paths = (
            []
            if kind == "unknown-selected-include"
            else [PIN_QUERY, "/api/v1/concept/ncit_26.09d/C1?include=minimal", sample]
        )
        assert [request[1] for request in receiver.requests] == paths


def test_noncomposable_sample_parameters_refuse_before_a_transport_grant_is_needed(
    tmp_path, monkeypatch, capsys
):
    with WireReceiver() as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        manifest = root / "manifest.yaml"
        section = yaml.safe_load(manifest.read_text())
        section["record"]["samples"] = ["/api/v1/concept/ncit_26.09d/C1?include=minimal&list=C1"]
        manifest.write_text(yaml.safe_dump(section))
        before = saved(root)
        assert (
            invoke(
                monkeypatch,
                root,
                policy,
                "--surface",
                "evs",
                "--request",
                "recorded/evs/concepts/C1.json",
            )
            == REFUSED_EXIT
        )
        assert (
            capsys.readouterr().err
            == "Recording failed: concept sample has missing or insufficient retained inputs.\n"
        )
        assert receiver.contacts == 0 and receiver.requests == []
        assert saved(root) == before
