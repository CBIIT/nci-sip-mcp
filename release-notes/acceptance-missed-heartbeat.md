# Brief ledger contention no longer fails an acceptance run

## Changes for users

A controller heartbeat that gets SQLite `SQLITE_BUSY` counts as a missed pulse, not a
failure while the previous pulse is fresh. Admission still fails closed when the heartbeat
goes stale. The SQLite wait, freshness window and request limits are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
