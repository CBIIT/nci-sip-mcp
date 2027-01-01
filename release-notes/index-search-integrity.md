# Protect indexed search results and reject ambiguous traversal codes

## Changes for users

Retired-only indexed searches reject a returned hit whose status says retired while its active flag
says otherwise. Validation is page-scoped; the search does not scan every matching concept before
reporting `totalKnown`. A first-page search without a cursor that waits for its turn pins the release
selected before the wait: it returns `cursor_expired` if only the build changed, and
`release_mismatch` if the release changed. Continuations remain pinned to their existing build.

A stored record without a nonblank retrieval time now returns an index error instead of being
assigned the current time. A caller-supplied hierarchy or neighborhood code containing a comma is
rejected before contacting the EVS (Enterprise Vocabulary Services) API.

## Upgrade

No action required.

## Security

No security fixes in this release.
