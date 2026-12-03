"""Finite content and authenticated selections fail closed at actual caller boundaries."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from http_receiver import PRODUCT_USER_AGENT, WireReceiver
from test_request_metadata import selected
from test_request_release_selection import response

from nci_sip_acceptance import request_budget, request_catalogue
from nci_sip_acceptance.request_authorization import RequestGrant
from nci_sip_acceptance.request_budget import ControlledRun
from nci_sip_acceptance.request_catalogue import compile_policy
from nci_sip_acceptance.request_supervision import SupervisedRun
from nci_sip_acceptance.request_transport import ControlledHttpPolicy
from nci_sip_mcp import release as release_module
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.http_client import HttpClient, RequestPolicyError
from nci_sip_mcp.invocation import call
from nci_sip_mcp.request_policy import using_request_policy

ROW = {
    "terminology": "ncit",
    "latest": True,
    "tags": {"monthly": "true"},
    "version": "26.09d",
    "terminologyVersion": "ncit_26.09e",
}
ROOT = "/api/v1/concept/ncit_26.09e"


@pytest.mark.parametrize("wrong_destination", [False, True])
def test_fhir_licence_header_reaches_only_the_selected_fhir_destination(
    tmp_path, wrong_destination
):
    key = "synthetic-fhir-license-key"
    with WireReceiver() as evs, WireReceiver() as fhir:
        environment = selected(evs.origin)
        environment = replace(
            environment,
            origins=environment.origins | {"evs-fhir": fhir.origin + "/fhir/r4"},
            credentials={"NCI_SIP_EVS_LICENSE_KEY": key},
        )
        policy = compile_policy(environment)
        wire = (
            "/fhir/r4/ValueSet/$expand?url=http%3A%2F%2Fncicb.nci.nih.gov%2Fxml%2Fowl%2F"
            "EVS%2FThesaurus.owl%3Ffhir_vs%3DC85492"
        )
        try:
            admitted = policy.authorization.admit(
                "GET",
                fhir.origin + wire,
                (
                    ("accept", "application/json"),
                    ("user-agent", PRODUCT_USER_AGENT),
                    ("x-evsrestapi-license-key", key),
                ),
                None,
            )
        except RequestPolicyError as error:
            admitted = error.reason
        assert isinstance(admitted, RequestGrant), "the configured FHIR request must be admitted"
        assert admitted.credential_origin == fhir.origin + "/fhir/r4"
        owner = SupervisedRun.create(policy.authorization, tmp_path / "run")

        def read():
            with using_request_policy(ControlledHttpPolicy(owner.run)):
                context = Context(
                    Settings(
                        evs_base_url=evs.origin,
                        evs_fhir_base_url=(evs if wrong_destination else fhir).origin + "/fhir/r4",
                        evs_license_key=key,
                        data_dir=tmp_path / "index",
                    )
                )
                return context.fhir.get_json(
                    "/ValueSet/$expand",
                    {"url": "http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl?fhir_vs=C85492"},
                )

        result = invoke(owner, read)
        snapshot = owner.run.snapshot()
        if wrong_destination:
            assert result["error"]["code"] == "upstream_unavailable"
            assert evs.contacts == fhir.contacts == 0
            assert evs.requests == fhir.requests == []
            assert (
                snapshot.failure,
                snapshot.logical,
                snapshot.attempts,
                snapshot.transport_entries,
            ) == ("authorization", 0, 0, 0)
            assert owner.snapshot()["state"] == "failed"
        else:
            assert result == {"ok": True}
            assert evs.contacts == 0 and evs.requests == []
            assert fhir.contacts == len(fhir.requests) == 1
            method, path, headers, body = fhir.requests[0]
            assert (method, path, body) == (
                "GET",
                wire,
                b"",
            )
            assert [
                (name.lower(), value) for name, value in headers if "license" in name.lower()
            ] == [("x-evsrestapi-license-key", key)]
            assert (
                snapshot.failure,
                snapshot.logical,
                snapshot.attempts,
                snapshot.transport_entries,
            ) == (None, 1, 1, 1)
            assert owner.snapshot()["state"] == "completed"


@contextmanager
def scenario(directory, replies):
    with WireReceiver([response(value) for value in replies]) as receiver:
        policy = compile_policy(selected(receiver.origin))
        yield receiver, policy, SupervisedRun.create(policy.authorization, directory)


def invoke(owner, operation):
    def execute():
        with owner:
            return operation()

    return call("owned", execute)


def client(receiver, owner):
    return HttpClient(
        receiver.origin,
        label="owned",
        timeout_seconds=1,
        max_attempts=1,
        retry_backoff_seconds=0,
        max_response_bytes=1024,
        size_bound="owned",
        request_policy=ControlledHttpPolicy(owner.run),
        user_agent=PRODUCT_USER_AGENT,
    )


def bindings(owner):
    with closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as connection:
        return connection.execute(
            "SELECT terminology,channel,version,pinned FROM release_bindings "
            "WHERE version IS NOT NULL ORDER BY terminology,channel"
        ).fetchall()


@pytest.mark.parametrize(
    "suffix,params,target",
    [
        ("/C4817", {"include": "full"}, ROOT + "/C4817?include=full"),
        ("/C4817/parents", None, ROOT + "/C4817/parents"),
        (
            "",
            {"list": ",".join(["C4817"] * 1000), "include": "summary"},
            ROOT + "?list=" + "%2C".join(["C4817"] * 1000) + "&include=summary",
        ),
    ],
)
def test_finite_single_relation_and_full_batch_reach_exact_wire(tmp_path, suffix, params, target):
    with scenario(tmp_path, [[ROW], {"ok": True}]) as (receiver, policy, owner):

        def read():
            policy.select_release(owner.run, channel="monthly")
            return client(receiver, owner).get_json(ROOT + suffix, params)

        assert invoke(owner, read) == {"ok": True}
        assert [(method, path, body) for method, path, _headers, body in receiver.requests] == [
            ("GET", "/api/v1/metadata/terminologies?terminology=ncit&latest=true&tag=monthly", b""),
            ("GET", target, b""),
        ]
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (2, 2, 2)
        assert receiver.contacts == len(receiver.requests)
        assert owner.snapshot()["state"] == "completed"


def test_globally_valid_undeclared_channel_refuses_before_discovery(tmp_path, monkeypatch):
    declaration = tmp_path / "policy.yaml"
    declaration.write_text(
        request_catalogue.POLICY.read_text().replace("[monthly, weekly]", "[monthly]")
    )
    monkeypatch.setattr(request_catalogue, "POLICY", declaration)
    with scenario(tmp_path, []) as (receiver, policy, owner):
        result = invoke(owner, lambda: policy.select_release(owner.run, channel="weekly"))
        assert result["error"]["code"] == "upstream_unavailable"
        assert receiver.contacts == 0 and bindings(owner) == []
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (0, 0, 0)


@pytest.mark.parametrize(
    "path,needs_selection",
    [
        pytest.param(
            "/api/v1/concept/go_2026-07-26/search?term=obsolete&type=contains&include=minimal%2Chighlights&fromRecord=0&pageSize=10",
            False,
            id="recorded-go-ungranted",
        ),
        pytest.param(
            "/api/v1/concept/ncit_99.99z/C4817?include=full", False, id="invalid-release-ungranted"
        ),
        pytest.param(
            "/api/v1/concept/mdr_29_0/10000000?include=summary",
            False,
            id="restricted-mdr-ungranted",
        ),
        pytest.param("/unknown", False, id="unknown-form"),
        pytest.param("/sparql", False, id="paused-sparql"),
        pytest.param("/si-api/v1/graphs", False, id="paused-ssis"),
        pytest.param("/NCIAPI/1.0/api/DataElement/2200604", False, id="held-cadsr"),
        pytest.param("/caDSR_Downloads/", False, id="held-ftp"),
        pytest.param("/invoke", False, id="held-contracts"),
        pytest.param("/api/v1/metadata/ncit_26.09e/roles/child", True, id="exact-child-path"),
        pytest.param(
            "/api/v1/concept/ncit_26.09e/search?term=other&type=contains&include=minimal%2Chighlights&fromRecord=0&pageSize=10",
            True,
            id="undeclared-search-text",
        ),
        pytest.param(
            "/fhir/r4/ValueSet/$expand?url=http%3A%2F%2Fncicb.nci.nih.gov%2Fxml%2Fowl%2FEVS%2FThesaurus.owl%3Ffhir_vs%3DC85492&count=1",
            False,
            id="fixture-ignored-field-not-permission",
        ),
    ],
)
def test_named_catalogue_exclusions_never_open_target(tmp_path, path, needs_selection):
    with WireReceiver([response([ROW])]) as receiver:
        environment = selected(receiver.origin)
        origins = dict.fromkeys(environment.origins, receiver.origin)
        origins["evs-fhir"] = receiver.origin + "/fhir/r4"
        policy = compile_policy(replace(environment, origins=origins))
        owner = SupervisedRun.create(policy.authorization, tmp_path)

        def read():
            if needs_selection:
                policy.select_release(owner.run, channel="monthly")
            return client(receiver, owner).get_json(path)

        result = invoke(owner, read)
        expected = int(needs_selection)
        assert receiver.contacts == len(receiver.requests) == expected
        assert result["error"]["code"] == "upstream_unavailable"
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (
            expected,
            expected,
            expected,
        )
        assert owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize(
    "path,params",
    [
        (ROOT, {"list": "C4817", "include": "summary", "extra": "1"}),
        (ROOT, {"list": "C4817", "include": "summary,history"}),
        (ROOT, {"list": "C999999998", "include": "summary"}),
        (ROOT, {"list": "", "include": "summary"}),
        (ROOT, {"list": ",".join(["C4817"] * 1001), "include": "summary"}),
        (ROOT + "?list=C4817&list=C4817&include=summary", None),
        (ROOT + "?list=%434817&include=summary", None),
        (ROOT + "/C4817/unreviewed", None),
        (ROOT + "/C4817/parents/child", None),
        (ROOT + "/C4817/parents?", None),
        (ROOT.replace("26.09e", "26.09d"), {"list": "C4817", "include": "summary"}),
    ],
)
def test_selected_content_refuses_undeclared_forms(tmp_path, path, params):
    with scenario(tmp_path, [[ROW]]) as (receiver, policy, owner):

        def read():
            policy.select_release(owner.run, channel="monthly")
            return client(receiver, owner).get_json(path, params)

        result = invoke(owner, read)
        # Diagnostics only (#545): name the refusal and the latched ledger cause in a failure
        # message. A diagnostic read that fails is reported, never raised over the assertion.
        why = _diagnosis(result, owner)
        assert result["error"]["code"] == "upstream_unavailable", why
        assert receiver.contacts == 1 and len(receiver.requests) == 1, why
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (1, 1, 1), why
        assert bindings(owner) == [("ncit", "monthly", "26.09d", "ncit_26.09e")], why
        assert owner.snapshot()["state"] == "failed", why


def _diagnosis(result, owner):
    parts = [f"error={result.get('error')!r}"]
    for name, read in (
        ("latched", lambda: owner.run.snapshot().failure),
        ("detail", owner.run.failure_detail),
    ):
        try:
            parts.append(f"{name}={read()!r}")
        except Exception as error:  # noqa: BLE001 - a failed diagnostic read is itself reported
            parts.append(f"{name}=<unreadable: {type(error).__name__}>")
    return "; ".join(parts)


def test_valid_segment_without_controller_selection_never_opens_content(tmp_path):
    with scenario(tmp_path, []) as (receiver, _policy, owner):
        result = invoke(
            owner,
            lambda: client(receiver, owner).get_json(ROOT, {"list": "C4817", "include": "summary"}),
        )
        assert result["error"]["code"] == "upstream_unavailable"
        assert receiver.contacts == 0 and bindings(owner) == []
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (0, 0, 0)


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [ROW, ROW],
        [{**ROW, "terminology": "go"}],
        [{**ROW, "tags": {"weekly": "true"}}],
        [{**ROW, "version": "invalid/segment"}],
        [{**ROW, "latest": False}],
        [{**ROW, "terminologyVersion": "ncit_26.09e/child"}],
    ],
)
def test_invalid_discovery_spends_cost_without_binding(tmp_path, rows):
    with scenario(tmp_path, [rows]) as (receiver, policy, owner):
        result = invoke(owner, lambda: policy.select_release(owner.run, channel="monthly"))
        assert isinstance(result, dict)
        assert result["error"]["code"] == "release_not_available"
        assert receiver.contacts == 1 and bindings(owner) == []
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (1, 1, 1)
        assert owner.snapshot()["state"] == "failed"


@pytest.mark.parametrize("conflict", [False, True])
def test_repeated_selection_retains_first_binding_and_all_costs(tmp_path, conflict):
    second = {**ROW, "version": "26.09f", "terminologyVersion": "ncit_26.09f"} if conflict else ROW
    with scenario(tmp_path, [[ROW], [second]]) as (receiver, policy, owner):
        original = policy.authorization.binding(b"synthetic-comparison-key")
        descriptor = owner.run.descriptor.to_record()

        def repeat():
            first = policy.select_release(owner.run, channel="monthly")
            return policy.select_release(owner.run, channel="monthly") == first

        result = invoke(owner, repeat)
        if conflict:
            assert result["error"]["code"] == "upstream_unavailable"
            assert owner.snapshot()["state"] == "failed"
        else:
            assert result is True and owner.snapshot()["state"] == "completed"
        assert bindings(owner) == [("ncit", "monthly", "26.09d", "ncit_26.09e")]
        assert policy.authorization.binding(b"synthetic-comparison-key") == original
        assert owner.run.descriptor.to_record() == descriptor
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (2, 2, 2)
        assert receiver.contacts == len(receiver.requests) == len([ROW, second])


@pytest.mark.parametrize("caller", ["attached", "different-authorization"])
def test_noncontroller_or_other_compilation_refuses_before_discovery(tmp_path, caller):
    with scenario(tmp_path, []) as (receiver, policy, owner):
        with pytest.raises(Exception) as denied, owner:
            if caller == "attached":
                owner.run.authorize_participant("owned-worker")
                run = ControlledRun.attach(
                    owner.run.descriptor, policy.authorization, participant="owned-worker"
                )
                policy.select_release(run, channel="monthly")
            else:
                foreign = replace(
                    policy, authorization=compile_policy(selected(receiver.origin)).authorization
                )
                foreign.select_release(owner.run, channel="monthly")
        assert type(denied.value) is RequestPolicyError
        assert denied.value.reason == "authorization"
        assert receiver.contacts == 0 and bindings(owner) == []
        snapshot = owner.run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (0, 0, 0)


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM release_bindings WHERE channel='monthly'",
        "UPDATE release_bindings SET pinned='ncit_26.09f' WHERE channel='monthly'",
        "DROP TABLE release_bindings",
    ],
)
def test_corrupt_or_missing_selection_state_never_resets(tmp_path, statement, monkeypatch):
    monkeypatch.setattr(request_budget, "_clock", lambda: 1000.0)
    milestones: list[str] = []
    with scenario(tmp_path, [[ROW]]) as (receiver, policy, owner):

        def tamper_and_read():
            policy.select_release(owner.run, channel="monthly")
            assert bindings(owner) == [("ncit", "monthly", "26.09d", "ncit_26.09e")]
            milestones.append("selected")
            with (
                closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as connection,
                connection,
            ):
                connection.execute(statement)
            milestones.append("tampered")
            return client(receiver, owner).get_json(ROOT, {"list": "C4817", "include": "summary"})

        failed: ExceptionGroup[Exception] | None = None
        try:
            invoke(owner, tamper_and_read)
        except ExceptionGroup as error:
            failed = error
        assert milestones == ["selected", "tampered"]
        assert [(method, path, body) for method, path, _headers, body in receiver.requests] == [
            ("GET", "/api/v1/metadata/terminologies?terminology=ncit&latest=true&tag=monthly", b"")
        ]
        assert receiver.contacts == 1
        assert isinstance(failed, ExceptionGroup)
        # Corrupt identity also prevents close and final projection; retain all three failures.
        assert list(map(type, failed.exceptions)) == [RequestPolicyError] * 3
        reason = "accounting" if statement == "DROP TABLE release_bindings" else "authorization"
        assert [error.reason for error in failed.exceptions] == [reason] * 3
        assert (
            json.loads((owner.run.directory / "summary.json").read_text())["state"] == "incomplete"
        )
        with closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as connection:
            assert connection.execute("SELECT logical,attempts,entered FROM run").fetchone() == (
                1,
                1,
                1,
            )
            exists = connection.execute(
                "SELECT name FROM sqlite_master WHERE name='release_bindings'"
            ).fetchall()
            if statement == "DROP TABLE release_bindings":
                assert exists == []
            else:
                assert exists == [("release_bindings",)]
                rows = connection.execute(
                    "SELECT version,pinned FROM release_bindings WHERE channel='monthly'"
                ).fetchall()
                assert rows == (
                    [] if statement.startswith("DELETE") else [("26.09d", "ncit_26.09f")]
                )


@pytest.mark.parametrize("substitute", [False, True])
def test_duplicate_authentic_selection_rows_refuse_before_content(tmp_path, substitute):
    with scenario(tmp_path, [[ROW], {"ok": True}]) as (receiver, policy, owner):

        def duplicate_and_read():
            policy.select_release(owner.run, channel="monthly")
            with closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as connection:
                connection.executescript("""
                    ALTER TABLE release_bindings RENAME TO original_bindings;
                    CREATE TABLE release_bindings AS SELECT * FROM original_bindings;
                    INSERT INTO release_bindings
                        SELECT * FROM original_bindings WHERE channel='monthly';
                """)
                if substitute:
                    with connection:
                        connection.execute("DELETE FROM release_bindings WHERE channel='weekly'")
                count = connection.execute("SELECT COUNT(*) FROM release_bindings").fetchone()[0]
                keys = connection.execute(
                    "SELECT terminology,channel FROM release_bindings ORDER BY channel"
                ).fetchall()
                assert count == (2 if substitute else 3)
                assert keys == (
                    [("ncit", "monthly")] * 2
                    if substitute
                    else [("ncit", "monthly"), ("ncit", "monthly"), ("ncit", "weekly")]
                )
            return client(receiver, owner).get_json(ROOT, {"list": "C4817", "include": "summary"})

        with pytest.raises(ExceptionGroup) as failed:
            invoke(owner, duplicate_and_read)
        assert [type(error) for error in failed.value.exceptions] == [RequestPolicyError] * 3
        assert [error.reason for error in failed.value.exceptions] == ["authorization"] * 3
        assert receiver.contacts == 1 and len(receiver.requests) == 1
        assert (
            json.loads((owner.run.directory / "summary.json").read_text())["state"] == "incomplete"
        )
        with closing(sqlite3.connect(owner.run.directory / "ledger.sqlite")) as connection:
            assert connection.execute("SELECT logical,attempts,entered FROM run").fetchone() == (
                1,
                1,
                1,
            )
            assert connection.execute("SELECT COUNT(*) FROM release_bindings").fetchone() == (
                2 if substitute else 3,
            )


@pytest.mark.parametrize("channel,reason", [("weekly", "authorization"), ("monthly", "deadline")])
def test_expired_selection_preserves_public_refusal_order(tmp_path, monkeypatch, channel, reason):
    declaration = tmp_path / "policy.yaml"
    declaration.write_text(
        request_catalogue.POLICY.read_text()
        .replace("[monthly, weekly]", "[monthly]")
        .replace("correlation: true", "correlation: false")
    )
    monkeypatch.setattr(request_catalogue, "POLICY", declaration)
    with WireReceiver() as receiver:
        policy = compile_policy(selected(receiver.origin))
        run = ControlledRun.create(policy.authorization, tmp_path)
        run.open()
        with monkeypatch.context() as clock, correlated("owned-expired-selection"):
            clock.setattr(
                request_budget,
                "time",
                SimpleNamespace(monotonic=lambda: run.started + run.authorization.limits.seconds),
            )
            with pytest.raises(Exception) as denied:
                policy.select_release(run, channel=channel)
        assert (type(denied.value), str(denied.value), denied.value.__cause__) == (
            RequestPolicyError,
            "Controlled upstream request refused.",
            None,
        )
        assert denied.value.reason == reason
        # Cleanup is a distinct public operation, outside the expired clock/context.
        run.close()
        snapshot = run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (0, 0, 0)
        assert snapshot.failure == reason and snapshot.state == "failed"
        assert receiver.contacts == 0 and receiver.requests == []


def test_expiry_after_validated_discovery_never_commits_selection(tmp_path, monkeypatch):
    with WireReceiver([response([ROW])]) as receiver:
        policy = compile_policy(selected(receiver.origin))
        run = ControlledRun.create(policy.authorization, tmp_path)
        run.open()
        resolve = release_module.resolve_evs_release

        def discover_then_expire(*args):
            selection = resolve(*args)
            restore.setattr(
                request_budget,
                "time",
                SimpleNamespace(monotonic=lambda: run.started + run.authorization.limits.seconds),
            )
            return selection

        with monkeypatch.context() as restore:
            restore.setattr(release_module, "resolve_evs_release", discover_then_expire)
            with pytest.raises(Exception) as denied:
                policy.select_release(run, channel="monthly")
        assert (type(denied.value), str(denied.value), denied.value.__cause__) == (
            RequestPolicyError,
            "Controlled upstream request refused.",
            None,
        )
        assert denied.value.reason == "deadline"
        run.close()
        snapshot = run.snapshot()
        assert (snapshot.logical, snapshot.attempts, snapshot.transport_entries) == (1, 1, 1)
        assert snapshot.failure == "deadline" and snapshot.state == "failed"
        assert receiver.contacts == 1 and len(receiver.requests) == 1
        with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection:
            assert connection.execute(
                "SELECT version,pinned FROM release_bindings WHERE channel='monthly'"
            ).fetchall() == [(None, None)]


def test_nonfinite_altered_ledger_preserves_initiating_and_cleanup_refusals(tmp_path):
    with WireReceiver() as receiver:
        policy = compile_policy(selected(receiver.origin))
        run = ControlledRun.create(policy.authorization, tmp_path)
        run.open()
        with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection:
            connection.executescript("""
                ALTER TABLE release_bindings RENAME TO original_bindings;
                CREATE TABLE release_bindings AS
                    SELECT terminology,channel,CAST(version AS REAL) AS version,pinned,mac
                    FROM original_bindings;
                UPDATE release_bindings SET version=1e999 WHERE channel='monthly';
            """)
            assert connection.execute(
                "SELECT typeof(version),version FROM release_bindings WHERE channel='monthly'"
            ).fetchone() == ("real", float("inf"))
        failures = []
        for operation in (lambda: policy.select_release(run, channel="monthly"), run.close):
            with pytest.raises(Exception) as denied:
                operation()
            assert type(denied.value) is RequestPolicyError
            failures.append((str(denied.value), denied.value.reason, denied.value.__cause__))
        assert failures == [("Controlled upstream request refused.", "accounting", None)] * 2
        assert receiver.contacts == 0 and receiver.requests == []
        assert (run.directory / "failed").read_text() == "accounting"
        with closing(sqlite3.connect(run.directory / "ledger.sqlite")) as connection:
            assert connection.execute("SELECT logical,attempts,entered FROM run").fetchone() == (
                0,
                0,
                0,
            )


def test_selection_wrong_run_has_sanitized_refusal():
    with WireReceiver() as receiver:
        policy = compile_policy(selected(receiver.origin))
        with pytest.raises(Exception) as refused:
            policy.select_release(object(), channel="monthly")
        assert (type(refused.value), str(refused.value), refused.value.__cause__) == (
            RequestPolicyError,
            "Controlled upstream request refused.",
            None,
        )
        assert refused.value.reason == "authorization"
        assert receiver.contacts == 0 and receiver.requests == []
