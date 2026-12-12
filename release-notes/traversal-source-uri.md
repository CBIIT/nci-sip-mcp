# Cite the EVS request that supplied traversal evidence

## Changes for users

Traversal results cite the successful pinned batch or level-limited descendant request in
`provenance.sourceUri`. In `expand_cohort`, child and exclusion assertions cite the batches
that returned those assertions. Reached nodes retain the URL of the request that first named them.

## Upgrade

Treat `sourceUri` as a request URL. It can contain `list`, `include` or `maxLevel` query
parameters. Read the concept's code from the result rather than parsing the URL.

## Security

No security fixes in this release.
