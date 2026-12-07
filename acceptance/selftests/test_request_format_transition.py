"""New runs use v2 formats; incompatible private evidence is never upgraded in place."""

import json
import sqlite3
from contextlib import closing

import pytest

from nci_sip_acceptance.request_authorization import (
    Authorization,
    ExactRequestFamily,
    Limits,
    ReleaseTarget,
    RequestGrant,
)
from nci_sip_acceptance.request_budget import ControlledRun
from nci_sip_acceptance.request_summary import read_summary
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_mcp.errors import RequestPolicyError

CURRENT_VERSION = 2


def authority():
    return Authorization((RequestGrant("GET", "http://127.0.0.1:9/owned", ()),), Limits(), "a" * 64)


def test_new_run_publishes_v2_without_placeholder_denials(tmp_path):
    # Given a fresh no-owner run, when it completes, its reader sees only the v2 contract.
    owner = SupervisedRun.create(authority(), tmp_path)
    with owner:
        pass
    path = owner.run.directory / "summary.json"
    value = json.loads(path.read_bytes())
    assert value["schemaVersion"] == CURRENT_VERSION
    assert set(value) == {
        "schemaVersion",
        "runId",
        "policySha256",
        "state",
        "limits",
        "reservations",
        "observed",
        "observationComplete",
    }
    assert (value["state"], value["observationComplete"]) == ("completed", True)
    assert read_summary(path, run_id=owner.run.descriptor.run_id, policy_sha256="a" * 64) == value


@pytest.mark.parametrize("version", [0, 1, 3])
def test_incompatible_ledger_version_refuses_attachment_without_rewriting(tmp_path, version):
    # Given incompatible stored evidence, when a worker attaches, admission is refused.
    run = ControlledRun.create(authority(), tmp_path)
    run.open()
    run.authorize_participant("worker")
    path = run.directory / "ledger.sqlite"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(f"PRAGMA user_version={version}")
    with pytest.raises(RequestPolicyError) as refused:
        ControlledRun.attach(run.descriptor, authority(), participant="worker")
    assert refused.value.reason == "accounting"
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (version,)


def test_current_ledger_still_allows_matching_attachment(tmp_path):
    run = ControlledRun.create(authority(), tmp_path)
    run.open()
    run.authorize_participant("worker")
    attached = ControlledRun.attach(run.descriptor, authority(), participant="worker")
    assert attached.snapshot().state == "open"


@pytest.mark.parametrize(
    "statement,binding,reason",
    [
        pytest.param("UPDATE run SET binding=?", None, "accounting", id="run-None-accounting"),
        pytest.param(
            "UPDATE release_bindings SET binding=?",
            None,
            "accounting",
            id="release_bindings-None-accounting",
        ),
        pytest.param(
            "UPDATE run SET binding=?", b"wrong", "authorization", id="run-wrong-authorization"
        ),
        pytest.param(
            "UPDATE release_bindings SET binding=?",
            b"wrong",
            "authorization",
            id="release_bindings-wrong-authorization",
        ),
    ],
)
def test_private_binding_shapes_keep_accounting_distinct_from_mismatches(
    tmp_path, statement, binding, reason
):
    # Malformed storage is accounting; valid bytes that disagree are authorization.
    family = ExactRequestFamily(
        RequestGrant("GET", "http://127.0.0.1:9/{release}/owned", ()),
        release=ReleaseTarget("ncit", ("monthly",)),
    )
    authorization = Authorization(authority().grants, Limits(), "a" * 64, families=(family,))
    run = ControlledRun.create(authorization, tmp_path)
    assert run.snapshot().state == "created"
    with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection, connection:
        changed = connection.execute(statement, (binding,))
        assert changed.rowcount == 1
    with pytest.raises(RequestPolicyError) as refused:
        run.snapshot()
    assert refused.value.reason == reason


@pytest.mark.parametrize("version,denials", [(1, True), (1, False), (2, True), (3, False)])
def test_summary_reader_rejects_old_and_mixed_shapes_without_rewriting(tmp_path, version, denials):
    owner = SupervisedRun.create(authority(), tmp_path)
    value = dict(owner.snapshot())
    value["schemaVersion"] = version
    value.pop("denials", None)
    if denials:
        value["denials"] = None
    path = tmp_path / "dated-summary.json"
    original = json.dumps(value).encode()
    path.write_bytes(original)
    with pytest.raises(RequestPolicyError) as refused:
        read_summary(path, run_id=owner.run.descriptor.run_id, policy_sha256="a" * 64)
    assert refused.value.reason == "accounting"
    assert path.read_bytes() == original
