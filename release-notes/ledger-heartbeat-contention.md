# Avoid false stale-heartbeat refusals during ledger contention

## Changes for users

Bounded acceptance runs allow a controller to finish permitted SQLite waits before declaring
its heartbeat stale. The controller-loss detection window is six seconds instead of two.
Expired or future heartbeats still terminally refuse new work. Request budgets, permissions
and run deadlines are unchanged; no retry or failed-run recovery was added.

## Upgrade

No action required. MCP tool behavior and schemas are unchanged.

## Security

No security fixes in this release. Bounded runs remain fail-closed when their controller's
heartbeat exceeds the documented window, and a later heartbeat cannot revive a failed run.
