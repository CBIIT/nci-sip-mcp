# Protect indexed search results and reject ambiguous traversal codes

## Changes for users

Retired-only search results keep a concept whose status and `active` flag conflict, preserve both
values, and attach a warning to that concept instead of discarding the page. Validation remains
page-scoped; the search does not scan every matching concept before reporting `totalKnown`. A
first-page indexed search uses the build active when it gets its turn if that build serves the
selected release. An implicit release resolved for an MCP call stays pinned while queued; if the
index no longer holds it, `release_mismatch` advises retrying with a release the index serves. A
command-line search with no release uses the release active at its turn. If a same-release build
replaces the index after an engine-state failure, the search retries once on the new build;
continuations remain pinned to their existing build.

A stored record with a missing, blank, or invalid retrieval time is returned without `retrievedAt`
and with a warning on that concept, never with the current time. A caller-supplied hierarchy or neighborhood code
containing a comma is rejected before contacting the EVS (Enterprise Vocabulary Services) API.

## Upgrade

No action required.

## Security

No security fixes in this release.
