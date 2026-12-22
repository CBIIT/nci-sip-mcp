# Bound MCP admission per server process

## Changes for users

The MCP server admits up to 290 tool starts per sliding second and 12 tool
calls and resource reads in progress, combined, per process. A resource read
uses a concurrency slot but does not count as a tool start. Slots stay occupied
until workers exit, even if a caller disconnects. Excess calls return
`bound_exceeded` before dispatch instead of being queued. Back off and retry.
These are local limits, not provider quotas or caller-fairness guarantees.

## Upgrade

No configuration change required. Clients that send bursts may need to apply
backoff when the server reports an admission bound.

## Security

No security fixes in this release.
