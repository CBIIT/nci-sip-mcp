# Show NCIt retirement and preserve progress during outages

## Changes for users

CLI `search` and `lookup` show `active` and `status` when EVS supplies them, without
`--include-raw`. Sample and full index updates reject concepts missing a boolean `active`
flag rather than storing a row that would break search. A blocked installer `status`
check no longer erases later completed steps, so an intact installation can start after
an outage without another `run`.

## Upgrade

No action required.

## Security

No security fixes in this release.
