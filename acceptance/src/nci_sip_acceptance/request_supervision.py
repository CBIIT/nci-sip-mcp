"""Controller-owned lifecycle and sanitized summary for explicit diagnostic callers."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from types import TracebackType
from typing import Self

from nci_sip_acceptance.request_authorization import Authorization
from nci_sip_acceptance.request_budget import ControlledRun
from nci_sip_acceptance.request_children import (
    CleanupDeadline,
    CompletionOwner,
    Completions,
    CompletionToken,
)
from nci_sip_acceptance.request_summary import RunSummary, SummaryState, project, publish
from nci_sip_mcp.errors import RequestPolicyError
from nci_sip_mcp.validation import PolicyReason

# Wait one second before attempting the next pulse. Lock waits and scheduling also
# consume the ledger's freshness window, so a missed pulse can leave the heartbeat stale.
PULSE_SECONDS = 1.0
JOIN_SECONDS = 2.0


class SupervisedRun:
    def __init__(self, run: ControlledRun) -> None:
        if type(run) is not ControlledRun:
            raise RequestPolicyError("authorization")
        run.require_supervision_owner()
        self.run = run
        self._state: SummaryState = "incomplete"
        self._entered = False
        self._initial_published = False
        self._finishing = False
        self._stop = threading.Event()
        self._observer_error: RequestPolicyError | None = None
        self._recording_errors: list[RequestPolicyError] = []
        self._observer = threading.Thread(target=self._observe, name="controlled-run-observer")
        self._completions = Completions(run.descriptor.run_id, run.descriptor.policy_sha256)
        self._deadline: CleanupDeadline | None = None
        self._deadline_lock = threading.Lock()
        self._resources_complete = False

    @classmethod
    def create(cls, authorization: Authorization, owned_directory: Path) -> Self:
        run = ControlledRun.create(authorization, owned_directory)
        run.enable_supervision()
        return cls(run)

    def snapshot(self) -> RunSummary:
        snapshot = self.run.snapshot()
        if self._controlled_cleanup:
            snapshot = replace(
                snapshot,
                observation_complete=(
                    snapshot.observation_complete
                    and self._resources_complete
                    and not self.pending_owners
                ),
            )
        return project(snapshot, self.run.authorization.limits, self._state)

    @property
    def pending_owners(self) -> tuple[str, ...]:
        return self._completions.pending

    @property
    def _controlled_cleanup(self) -> bool:
        return self._completions.used

    def register_completion(self, owner: CompletionOwner, *, participant: str) -> CompletionToken:
        if not self._entered or self._finishing:
            raise RequestPolicyError("authorization")
        self.run.authorize_participant(participant)
        return self._completions.register(owner, participant)

    def cleanup_deadline(self) -> CleanupDeadline:
        with self._deadline_lock:
            if self._deadline is None:
                try:
                    self._deadline = CleanupDeadline()
                except BaseException:
                    self._deadline = CleanupDeadline(None)
                    raise
            return self._deadline

    def _publish(self) -> None:
        publish(self.run.directory / "summary.json", self.snapshot())

    def __enter__(self) -> Self:
        if self._entered:
            raise RequestPolicyError("closed")
        self.run.require_supervision_owner()
        self._entered = True
        try:
            self._publish()
            self._initial_published = True
            self._start_observer()
            self.run.open()
        except BaseException as error:
            self._finish(error)
            raise
        return self

    def _start_observer(self) -> None:
        try:
            self._observer.start()
        except OSError, RuntimeError:
            raise RequestPolicyError("accounting") from None

    def _observe(self) -> None:
        while not self._stop.wait(PULSE_SECONDS):
            if self._finishing:
                return
            try:
                self._pulse()
            except RequestPolicyError:
                # The ledger retains the original reason; a pulse is not a second event.
                self._stop.set()
            except OSError, RuntimeError, subprocess.SubprocessError:
                self._inspection_failed()

    def _pulse(self) -> None:
        self.run.heartbeat()

    def _inspection_failed(self) -> None:
        self._observer_error = RequestPolicyError("accounting")
        self._record_failure(self._observer_error, "accounting")
        self._stop.set()

    def _record_failure(self, error: BaseException, reason: PolicyReason) -> None:
        try:
            self.run._mark_failed(reason, event=error)
        except RequestPolicyError as recording_error:
            self._recording_errors.append(recording_error)

    def _join(self) -> None:
        if self._observer.ident is not None:
            timeout = JOIN_SECONDS
            if self._controlled_cleanup:
                deadline = self._deadline
                assert deadline is not None  # noqa: S101 - cleanup captures it even on clock failure.
                timeout = min(timeout, deadline.remaining())
            self._observer.join(timeout=timeout)
            if self._observer.is_alive():
                raise RequestPolicyError("accounting")

    @staticmethod
    def _collect(actions: Iterable[Callable[[], object]]) -> list[BaseException]:
        errors: list[BaseException] = []
        for action in actions:
            try:
                action()
            except (BaseExceptionGroup, RequestPolicyError, KeyboardInterrupt, SystemExit) as error:
                errors.append(error)
            except OSError, RuntimeError, subprocess.SubprocessError:
                errors.append(RequestPolicyError("accounting"))
            except BaseException as error:  # noqa: BLE001 - preserve unexpected initiating/cleanup events.
                errors.append(error)
        return errors

    def _finish(self, initiating: BaseException | None) -> None:
        self._finishing = True
        # Observer never publishes: only the controller writes initial/final projections.
        errors = [initiating] if initiating is not None else []
        self._cleanup(errors, terminal=initiating is None)
        errors.extend(self._collect([lambda: self._finalize(not errors)]))
        if errors:
            self._state = "failed"
            self._note_failure_detail(errors[0])
        if len(errors) > (initiating is not None):
            if len(errors) == 1:
                raise errors[0] from None
            raise BaseExceptionGroup("Controlled run failed.", errors) from None

    def _note_failure_detail(self, error: BaseException) -> None:
        # The final failure is what CI prints; the sibling file dies with the run directory.
        detail = self.run.failure_detail()
        if detail is not None:
            error.add_note(f"ledger failure detail: {json.dumps(detail)}")
        try:
            note = self._refusals_note()
            if note is not None:
                error.add_note(note)
        except Exception:  # noqa: BLE001 - a failing diagnostic note sink leaves the failure as it is.
            return

    def _refusals_note(self) -> str | None:
        try:
            refusals = self.run.immediate_refusals()
        except Exception:  # noqa: BLE001 - a diagnostic read must not replace the failure.
            return "immediate ledger refusals: [] dropped=unknown"
        if not (refusals["records"] or refusals["dropped"]):
            return None
        records, dropped = "[]", refusals["dropped"] + len(refusals["records"])
        with suppress(Exception):  # Serialisation is diagnostic too: its records count as lost.
            records, dropped = json.dumps(refusals["records"]), refusals["dropped"]
        return f"immediate ledger refusals: {records} dropped={dropped}"

    def _cleanup(self, errors: list[BaseException], *, terminal: bool) -> None:
        # Capture once before closure; mode can become visible atomically with a racing offer.
        errors.extend(self._collect([self.cleanup_deadline]))
        errors.extend(self._collect([self._close_admission]))
        errors.extend(self._collect([self._completions.seal]))
        self._stop.set()
        resources = self._collect([self._join])
        reported_fallbacks: set[PolicyReason] = set()
        if terminal:
            known = self._terminal_failures(errors, reported_fallbacks=reported_fallbacks)
            errors[:0] = [error for error in known if not self._contains(errors, error)]
        if self._controlled_cleanup:
            resources.extend(self._settle_completions())
            self._resources_complete = not resources
        errors.extend(resources)
        errors.extend(self._observed_failures(errors, reported_fallbacks=reported_fallbacks))

    def _settle_completions(self) -> list[BaseException]:
        deadline = self.cleanup_deadline()
        return self._collect(
            lambda token=token: self._completions.settle(token, deadline)
            for token in self._completions.seal()
        )

    def _observed_failures(
        self, errors: list[BaseException], *, reported_fallbacks: set[PolicyReason]
    ) -> list[BaseException]:
        observed: list[BaseException] = []
        if self._observer_error is not None:
            observed.append(self._observer_error)
        observed.extend(self._recording_errors)
        if self._controlled_cleanup:
            # Settlement can publish the original event after an earlier lookup failed.
            observed.extend(
                self._terminal_failures(errors + observed, reported_fallbacks=reported_fallbacks)
            )
        return [error for error in observed if not self._contains(errors, error)]

    def _terminal_failures(
        self, errors: list[BaseException], *, reported_fallbacks: set[PolicyReason]
    ) -> list[BaseException]:
        retained: list[BaseException] = []

        def observe() -> None:
            # Validate private identity and counters before selecting the event.
            self.run.snapshot()
            failure, event = self.run._failure_record()
            if failure is None:
                return
            if event is None:
                if failure in reported_fallbacks:
                    return
                retained.append(RequestPolicyError(failure))
                reported_fallbacks.add(failure)
            elif not self._contains(errors, event):
                retained.append(event)

        # Normalize new lookup failures, never the already-classified retained event.
        return self._collect([observe]) + retained

    @staticmethod
    def _contains(
        errors: list[BaseException] | tuple[BaseException, ...], event: BaseException
    ) -> bool:
        return any(
            error is event
            or (
                isinstance(error, BaseExceptionGroup)
                and SupervisedRun._contains(error.exceptions, event)
            )
            for error in errors
        )

    def _close_admission(self) -> None:
        errors = self._collect([self.run.close])
        if errors:
            errors.extend(self._collect([lambda: self._record_failure(errors[0], "accounting")]))
            if len(errors) == 1:
                raise errors[0] from None
            raise BaseExceptionGroup("Controlled admission closure failed.", errors) from None

    def _finalize(self, clean: bool) -> None:
        snapshot = self.run.snapshot()
        complete = self.snapshot()["observationComplete"]
        success = all((clean, snapshot.state == "closed", complete))
        self._state = "completed" if success else "failed"
        if self._initial_published:
            self._publish()
        if clean and (snapshot.state == "failed" or not complete):
            raise RequestPolicyError(snapshot.failure or "accounting")

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._finish(error)
