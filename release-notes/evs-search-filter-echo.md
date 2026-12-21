# Refuse EVS search pages that misreport filters

## Changes for users

Filtered EVS searches now return `upstream_unavailable` when a page omits, misstates or cannot
report a requested filter. This also applies to empty pages and continuations.

## Upgrade

No action required.

## Security

No security fixes in this release.
