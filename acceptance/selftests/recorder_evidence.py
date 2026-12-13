"""Failure-only JUnit evidence for the selected-recording loopback tests."""

import json
from contextlib import suppress
from typing import get_args

from nci_sip_acceptance import (
    record_selection,
    request_budget,
    request_failure,
    request_supervision,
)
from nci_sip_mcp.errors import RequestPolicyError

UNAVAILABLE = "unavailable"
# Counts describe receiver progress only. Saturate pathological contact counts in the report.
MAX_REPORTED_COUNT = 255
MAX_REASON_BYTES = max(map(len, request_budget.REASONS))
STAGES = get_args(request_budget.Stage)
SITES = {
    request_budget.ControlledRun._fresh.__code__: "_fresh",
    request_budget.AttemptLease.read.__code__: "read",
}


def _reason(error):
    if isinstance(error, RequestPolicyError) and type(error.reason) is str:
        return request_budget.REASONS.get(error.reason, UNAVAILABLE)
    return UNAVAILABLE


def _site(event):
    # Code identities, not traceback strings, constrain the emitted function vocabulary.
    frame = event.__traceback__ if event is not None else None
    while frame is not None:
        if site := SITES.get(frame.tb_frame.f_code):
            return site
        frame = frame.tb_next
    return UNAVAILABLE


def _detail(run):
    detail = request_failure.validated_detail(run.failure_detail())
    if detail is None:
        return UNAVAILABLE
    # Do not publish arbitrary function/participant strings or traceback and lock-holder data.
    projected = {"category": detail["category"]}
    if "sqlite_errorcode" in detail:
        projected["sqlite_errorcode"] = detail["sqlite_errorcode"]
        projected["sqlite_errorname"] = detail["sqlite_errorname"]
    return projected


def _first(run):
    # Read the authoritative marker without invoking a read that can itself latch a failure.
    with (run.directory / "failed").open("rb") as marker:
        reason = request_budget.REASONS.get(marker.read(MAX_REASON_BYTES + 1).decode("ascii"))
    if reason is None:
        return UNAVAILABLE
    event = run._marker_failure
    return {
        "reason": reason,
        "raised_in": _site(event) if _reason(event) == reason else UNAVAILABLE,
        "detail": _detail(run),
    }


def _immediate_stage(run):
    records = run.immediate_refusals()["records"]
    return records[0]["stage"] if records and records[0]["stage"] in STAGES else UNAVAILABLE


def observe_recorder(monkeypatch):
    first, immediate_stage, cli_reason = UNAVAILABLE, UNAVAILABLE, UNAVAILABLE
    note = request_supervision.SupervisedRun._note_failure_detail
    format_failure = record_selection.failure

    def observe_note(owner, error):
        nonlocal first, immediate_stage
        note(owner, error)
        # Diagnostics are optional and must not replace the original outcome.
        with suppress(Exception):
            first = _first(owner.run)
        with suppress(Exception):
            immediate_stage = _immediate_stage(owner.run)

    def observe_format(error):
        nonlocal cli_reason
        cli_reason = _reason(error)
        return format_failure(error)

    def report(receiver):
        return "Recorder evidence: " + json.dumps(
            {
                "first_refusal": first,
                "first_immediate_stage": immediate_stage,
                "cli_reason": cli_reason,
                "contacts": min(receiver.contacts, MAX_REPORTED_COUNT),
                "requests": min(len(receiver.requests), MAX_REPORTED_COUNT),
            },
            sort_keys=True,
        )

    monkeypatch.setattr(request_supervision.SupervisedRun, "_note_failure_detail", observe_note)
    monkeypatch.setattr(record_selection, "failure", observe_format)
    return report
