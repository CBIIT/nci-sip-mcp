# caDSR production context names use the v1 endpoint

## Changes for users

`list_contexts` uses `/NCILovAPI/1.0/api/v1/context_names` on production as well as
staging. The returned `sourceUri` identifies that endpoint.

## Upgrade

No action required for MCP clients. The updated server is for use after caDSR's
production cutover, scheduled for 15 December 2026.

## Security

No security fixes in this release.
