# Read GDC values through exact pinned concept mappings

## Changes for users

`resolve_stored_value` and `ground_value` share one GDC reader. It reads the concept's
release-pinned maps and separately verifies the GDC map-set identity. Term-search paging
and its moving-total check are removed. Returned map rows are not backfilled with fields
the exact route omits. Provenance identifies both requests, including an empty stored-value
hop in grounding.

## Upgrade

No action required. No client argument changes. Direct resolution still returns
`bound_exceeded` above 1,000 GDC rows; grounding retains its per-hop truncation and delivers
the other hops.

## Security

No security fixes in this release. No authorization or credential changes. Release mismatch
checks remain, and authorization is checked before the map-set read and again before the
exact mapping request.
