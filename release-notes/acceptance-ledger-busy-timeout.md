# Give contended acceptance ledgers more time

## Changes for users

Acceptance ledger reads and writes give SQLite up to two seconds to wait for a lock,
capped by the time left on the participant's run clock when the connection opens.
SQLite errors still close admission.

## Upgrade

No action required.

## Security

No security fixes in this release.
