# Acceptance reports no longer read as complete when the runner failed

## Changes for users

Each acceptance report now records `completion`: `completed`, or `runner-failed` when a guarded
native run's start, admission, controller, cleanup or session finish failed. Only `completed`
makes a report complete. A runner failure keeps every test's own outcome visible. Report
rendering, the expected-outcome ratchet and drift checks refuse it; the functional-status live
table labels it Incomplete and keeps its counts; the validation companion shows its cases and
withholds tool verdicts. A run with ordinary failed tests stays complete and
inspectable. Every report is now published by replacing its file, so a failed publication
leaves the earlier file rather than a new report. The MCP server is unchanged.

## Upgrade

Reports written before this release have no `completion` and are now read as incomplete
("completion unrecorded"): their test outcomes stay visible, without tool verdicts. Re-run the
suite to produce a report that can be rendered or checked. A failed invocation may leave an
earlier report at its `--report` path; use an unused path for a fresh validation.

## Security

No security fixes in this release.
