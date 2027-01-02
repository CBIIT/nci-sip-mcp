# Protect indexed search results and reject ambiguous traversal codes

## Changes for users

Retired-only search results keep a concept whose status and `active` flag conflict, preserve both
values, and attach a warning to that concept instead of discarding the page. Validation remains
page-scoped; the search does not scan every matching concept before reporting `totalKnown`. A
An MCP first-page search stays pinned to its selected release while queued and retries once only
on a replacement that serves it; otherwise `release_mismatch` names a served release or advises
the operator to rebuild and activate the requested one. A command-line search without a release
starts on the active index and, after an eligible failed attempt, retries on the index active then,
even if the release changed. Continuations remain pinned to their existing build.

A stored record with a missing, blank, or invalid retrieval time is returned without `retrievedAt`
and with a warning on that concept, never with the current time. A caller-supplied hierarchy or neighborhood code
containing a comma is rejected before contacting the EVS (Enterprise Vocabulary Services) API.

## Upgrade

No action required.

## Security

No security fixes in this release.
