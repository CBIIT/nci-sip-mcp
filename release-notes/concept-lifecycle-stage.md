# Derived concept lifecycle stage

## Changes for users

Full concept records across terminologies and traversal nodes include an optional `stage`:
`retired`, `obsolete`, `deprecated`, or `active`. `expand_cohort` includes the root concept's stage
in its summary. The value summarizes the source fields without changing `active`, `status`, or
`statuses`. A top-level archive mark or a returned `owl:deprecated=true` property yields `retired`,
as does `Retired_Concept`; Obsolete and Deprecated statuses yield their matching stages. Otherwise
`active=false` yields `retired`, and missing or unknown statuses yield `active`. An archive-built
index uses its top-level `owl:deprecated=true` mark. A live or REST-built result uses the property
only when it is returned; there is no extra read or warning when it is absent. Stage may differ from
an archive-built result when the live response lacks the mark. A retired-code replacement summary
and code-only results omit `stage`.

## Upgrade

No action required. Callers that validate complete result objects can allow the optional `stage`
field on concept records, traversal nodes, and cohort summaries. A retired-code replacement
summary and code-only results do not include it.

## Security

No security fixes in this release.
