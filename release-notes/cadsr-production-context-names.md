# caDSR production context names use the v1 endpoint

## Changes for users

`list_contexts` uses `/NCILovAPI/1.0/api/v1/context_names` on production as well as
staging. The returned `sourceUri` identifies that endpoint.

## Upgrade

No change to the MCP arguments. On 15 December 2026,
[anonymous production probes](https://github.com/CBIIT/nci-sip-mcp/issues/921#issuecomment-7749248002)
returned 404 on the old route and 401 on v1. Production v1 requires an authorized
production credential. Authenticated production `list_contexts` has not been verified;
do not use the staging credential in production.

## Security

No security fixes in this release.
