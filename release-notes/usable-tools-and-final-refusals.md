# Secured servers list only usable tools, and a final refusal says so

## Changes for users

On a server with caller permissions, `tools/list` now leaves out a tool when the caller lacks a
permission that the tool always needs. Before, a caller with `ground_value` but without
`get_concept` saw the tool, and every call was refused. `search_tools` already followed this rule.
Nobody gains or loses access: the same calls are allowed as before.

When the operator's request policy refuses a request to an upstream service, the error no longer
says "Retry later". It now says not to repeat the call and to contact the service operator. The
error code stays `upstream_unavailable`.

## Upgrade

No action required. If a tool disappears from a caller's list, grant the additional permissions
named in the caller permissions guide.

## Security

No security fixes in this release.
