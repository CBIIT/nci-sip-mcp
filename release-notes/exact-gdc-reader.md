# Read GDC values through exact pinned concept mappings

## Changes for users

`resolve_stored_value` and `ground_value` share one GDC reader. It reads the concept's
release-pinned maps and separately verifies the GDC map-set identity. Term-search paging
and its moving-total check are removed. Returned map rows are not backfilled with fields
the exact route omits. Provenance identifies both requests, including an empty stored-value
hop in grounding.

## Upgrade

Clients reading GDC `provenance.upstream` must use `mapset.record` and `mapset.sourceUri`
for the map-set origin, and `map` for each stored value's mapping, instead of reading a raw
map-set record or term-search row there. Compact map rows no longer carry term-search fields
such as `mapsetCode` and `sourceTerminologyVersion`; read the stored value's `source.mapset`
and `source.version` for the verified map-set identity and release.

## Security

No security fixes in this release. No authorization or credential changes. Release mismatch
checks remain, and authorization is checked before the map-set read and again before the
exact mapping request.
