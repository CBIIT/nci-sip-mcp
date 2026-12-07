"""Selected recording at the operator CLI, using only an owned loopback upstream.

Given a permitted selection and retained evidence, when the operator records it, then
only its complete plan is contacted and only its declared outputs change. The receiver
observes TCP/HTTP contacts; it does not inspect unrelated processes or upstream hosts.
"""

import base64
import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from http import HTTPStatus

import pytest
import yaml
from http_receiver import PRODUCT_USER_AGENT, WireReceiver

from nci_sip_acceptance import environments, record, request_catalogue
from nci_sip_acceptance.fixture_server import FixtureServer, load_fixtures
from nci_sip_acceptance.request_authorization import Authorization, Limits
from nci_sip_mcp.errors import RequestPolicyError
from nci_sip_mcp.http_client import HttpClient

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
            dict(request[2])["user-agent"] == PRODUCT_USER_AGENT for request in receiver.requests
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
        (("record", "samples"), ["/not-a-concept"], "concept sample path"),
        (("record", "requests", 0, "path"), "https://wrong.example/selected", "request path"),
        (("record", "requests", 0, "status"), 99, "expected recording HTTP status"),
        (("record", "derived"), [{"fixture": "crafted/local.json"}], "incomplete derived request"),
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


@pytest.mark.parametrize("mismatch", [False, True])
def test_only_samples_touching_selected_concepts_are_fetched(
    tmp_path, monkeypatch, capsys, mismatch
):
    projected = {"code": "C1", "name": "fresh"}
    sampled = projected | {"name": "different"} if mismatch else projected
    with WireReceiver([reply(release()), reply(projected), reply(sampled)]) as receiver:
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


@pytest.mark.parametrize("kind", ["redirect", "large-error", "interrupted"])
def test_failed_exchange_preserves_all_outputs_and_never_redirects(
    tmp_path, monkeypatch, capsys, kind
):
    response = reply(b'{"version":"26.09d"}', 302, "Location: http://127.0.0.1:9/forbidden\r\n")
    if kind == "large-error":
        response = reply(b" " * 5000, 404)
    elif kind == "interrupted":
        response = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{}"
    with WireReceiver([reply(release()), response]) as receiver:
        root = tmp_path / "fixtures"
        root.mkdir()
        policy = inputs(root, receiver.origin)
        if kind == "large-error":
            manifest = root / "manifest.yaml"
            section = yaml.safe_load(manifest.read_text())
            section["record"]["requests"][0]["status"] = 404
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
        assert [request[1] for request in receiver.requests] == [PIN_QUERY, "/selected"]
        assert saved(root) == before
        assert capsys.readouterr().err
