# Share upstream request rates and pause on overload

## Changes for users

HTTP 429, 503 or 504 headers pause the API group on that server for up to 180 seconds.
New calls during the pause or recovery trial get `upstream_unavailable` at once.
`surface` names the service. `retryAfter` gives whole seconds rounded up, at least `"1"`.
The server uses padded `Retry-After` values for timing but does not show them in errors.
The original request can still retry. At most 11 calls can wait on one group's rate or
overload retry. Rate refusals give `bound_exceeded` with `api_waiters` if full or `deadline`
if out of time. Neither refusal returns partial content.

Governed stateful HTTP refuses a fifth open session for the same verified principal on
that server with HTTP 503. Existing sessions continue.

## Upgrade

Before starting governed HTTP set `NCI_SIP_EVS_STARTS_PER_SECOND`,
`NCI_SIP_CADSR_STARTS_PER_SECOND` and `NCI_SIP_SSIS_STARTS_PER_SECOND`. Divide each total
among all sending servers and jobs, including rollout overlap. CLI, stdio and
trusted-local HTTP still allow unset rates. See [settings](../QUICKSTART.md#settings).
Embedded governed servers must share one limiter among all clients of each API group.
Controlled HTTP providers use `on_start.timeout_seconds` after admission, including time
spent taking the lock. Call `on_start.on_headers` before reading the body.

## Security

API rates, pauses and session caps apply per server, even when several servers run in one
process. They do not replace gateway quotas or upstream enforcement.
