# Incomplete or contradictory upstream replies are refused

## Changes for users

When EVS sends something other than a list where a concept's synonyms, definitions, properties,
children, parents, roles or associations belong, the call now fails with `upstream_unavailable`.
Before, an empty object, an empty text, `false` or `0` in that place was read as an empty list, so
`expand_cohort` could keep a code that a role excludes, and an index build could store a concept
without its synonyms. No recorded EVS reply has this form.

## Upgrade

No action required.

## Security

No security fixes in this release.
