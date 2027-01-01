# Protect indexed search results and reject ambiguous traversal codes

## Changes for users

Retired-only searches now reject a concept whose status says retired while its active flag says
otherwise. Searches that wait for their turn no longer answer from a replacement index: they
return `cursor_expired` if its release is unchanged and `release_mismatch` if the release changed.

A stored record without a nonblank retrieval time now returns an index error instead of being
assigned the current time. Hierarchy and neighborhood requests with a comma in the code are
rejected before contacting the EVS (Enterprise Vocabulary Services) API.

## Upgrade

No action required.

## Security

No security fixes in this release.
