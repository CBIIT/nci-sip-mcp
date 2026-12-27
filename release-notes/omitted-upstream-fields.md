# Omitted upstream fields stay absent and every source is named

## Changes for users

`ground_value` with a CRDC commons now names its caDSR read in the result's provenance
(`provenance.upstream.cadsr`), also when no stored value is found. Before, an empty list gave no
sign that caDSR had been read.

When EVS returns a role or association without a usable name, the whole call that follows such
relations now fails with `upstream_unavailable`. This concerns `get_concept_neighborhood`,
`expand_cohort` and the `traverse` command. Before, the server gave the relation the name of its
kind, such as `role`. Repeating the call will probably not help, because the content of a release
does not change. `get_concept_neighborhood` with other `kinds`, and `traverse` with other
`edge_types`, avoid the relation; `expand_cohort` always follows roles.

The `lookup` command refuses an EVS concept without a usable code or name, and `index-sample` one
without a usable name, also as `upstream_unavailable`. A name of only spaces counts as unusable,
also in the tools that return concepts.

In the evidence of `lookup` and `search`, a definition or synonym no longer shows `null` for a
`type`, `source` or `term_type` that EVS did not send: the field is absent. A `null` that EVS did
send stays.

## Upgrade

Read `type`, `source` and `term_type` of definitions and synonyms as optional fields. An index
built before this version keeps the `null` values in its stored evidence until it is built again.

## Security

No security fixes in this release.
