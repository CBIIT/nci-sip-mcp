# NCIt concept lifecycle stage

## Changes for users

Concept records now include an optional `stage`: `retired`, `obsolete`, `deprecated`, or `active`.
It summarizes the source's retirement and status evidence without changing `active`, `status`, or
`statuses`. Code-only results remain unchanged and have no `stage`.

## Upgrade

No action required. Callers that validate complete result objects can allow the optional
`stage` field on concept records.

## Security

No security fixes in this release.
