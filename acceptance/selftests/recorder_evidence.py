"""Failure-only JUnit evidence for the selected-recording loopback tests."""

import json
from contextlib import suppress

from nci_sip_acceptance import (
    record_selection,
    request_budget,
    request_supervision,
)
from nci_sip_mcp.errors import RequestPolicyError

UNAVAILABLE = "unavailable"
# Counts describe receiver progress only. Saturate pathological contact counts in the report.
MAX_REPORTED_COUNT = 255
MAX_REASON_BYTES = max(map(len, request_budget.REASONS))
SITES = {
    "ControlledRun._fresh": "_fresh",
    "AttemptLease.read": "read",
}
# Keep only fixed public lines. In particular, ValueError text may be arbitrary.
FIXED_STDERR = (
    "Recording failed: Controlled upstream request refused..\n",
    "Recording failed: recording release discovery failed.\n",
    "Recording failed: recording I/O or decoding failed.\n",
    "Recording failed: recording transport or upstream validation failed.\n",
)


def _reason(error):
    if isinstance(error, RequestPolicyError) and type(error.reason) is str:
        return request_budget.REASONS.get(error.reason, UNAVAILABLE)
    return UNAVAILABLE


def _site(event):
    # Match the owned module and fixed code names only when the traceback is available.
    frame = event.__traceback__ if event is not None else None
    while frame is not None:
        if frame.tb_frame.f_globals is vars(request_budget) and (
            site := SITES.get(frame.tb_frame.f_code.co_qualname)
        ):
            return site
        frame = frame.tb_next
    return UNAVAILABLE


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
    }


def observe_recorder(monkeypatch):
    first, cli_reason = UNAVAILABLE, UNAVAILABLE
    note = request_supervision.SupervisedRun._note_failure_detail
    format_failure = record_selection.failure

    def observe_note(owner, error):
        nonlocal first
        note(owner, error)
        # Diagnostics are optional and must not replace the original outcome.
        with suppress(Exception):
            first = _first(owner.run)

    def observe_format(error):
        nonlocal cli_reason
        cli_reason = _reason(error)
        return format_failure(error)

    def report(receiver, stderr):
        evidence = "Recorder evidence: " + json.dumps(
            {
                "first_refusal": first,
                "cli_reason": cli_reason,
                "contacts": min(receiver.contacts, MAX_REPORTED_COUNT),
                "requests": min(len(receiver.requests), MAX_REPORTED_COUNT),
            },
            sort_keys=True,
        )
        return evidence + ("\n" + stderr.rstrip("\n") if stderr in FIXED_STDERR else "")

    monkeypatch.setattr(request_supervision.SupervisedRun, "_note_failure_detail", observe_note)
    monkeypatch.setattr(record_selection, "failure", observe_format)
    return report
