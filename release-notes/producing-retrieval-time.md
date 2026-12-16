# Date provenance from the response that supplied the data

## Changes for users

Grounding graph results, GDC stored values, matching items, and traversal records now report
`retrievedAt` from their producing response. A repeated result reused within one call keeps its
original timestamp.

## Upgrade

Read `retrievedAt` from each item's provenance. Multiple upstream reads in one result can have
different timestamps.

## Security

No security fixes in this release.
