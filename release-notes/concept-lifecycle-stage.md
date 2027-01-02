# Derived concept lifecycle stage

## Changes for users

Full concept records across terminologies and traversal nodes include an optional `stage`:
`retired`, `obsolete`, `deprecated`, or `active`. `expand_cohort` includes the root concept's stage
in its summary. The value summarizes the source fields without changing `active`, `status`, or
`statuses`. `stage` is `retired` for a top-level archive `owl:deprecated=true` mark, a property with
that value in the EVS response, or `Retired_Concept` status. Otherwise, `Obsolete_Concept` and
`Deprecated_Concept` give `obsolete` and `deprecated`; then live `active=false` gives `retired`, and
remaining concepts are `active`. Without an active value, status, or deprecation mark, `stage` is
absent. Archive-built indexes use the top-level mark; REST-built indexes use properties recorded
in stored items. Live calls use the property only when EVS returns it in that call; there is no
extra read or warning when it is absent. `get_concept` and
`get_concepts` use the property for stage when `include` selects `properties` or `semanticType`, but
only `properties` includes it in the result. Hierarchy, neighborhood and cohort reads do not fetch
it, so stage can differ by tool when the property is the only retirement evidence. A retired-code
replacement summary and code-only results omit `stage`.

## Upgrade

No action required. Callers that validate complete result objects can allow the optional `stage`
field on concept records, traversal nodes, and cohort summaries. A retired-code replacement
summary and code-only results do not include it.

## Security

No security fixes in this release.
