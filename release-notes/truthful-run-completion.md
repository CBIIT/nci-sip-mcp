# Acceptance reports no longer read as complete when the runner failed

## Changes for users

Each acceptance report now records `completion`: `completed`, or `runner-failed` when the guarded
native run's controller, cleanup or session finish failed. Only `completed` makes a report
complete. A runner failure keeps every test's own outcome visible but is refused by report
rendering, the expected-outcome ratchet, drift checks, the functional-status live table and the
validation companion's tool verdicts. A run with ordinary failed tests stays complete and
inspectable. The MCP server is unchanged.

## Upgrade

Reports written before this release have no `completion` and are now read as incomplete
("completion unrecorded"): their test outcomes stay visible, without tool verdicts. Re-run the
suite to produce a report that can be rendered or checked.

## Security

No security fixes in this release.
