# Share upstream request rates and pause on overload

## Changes for users

Calls to the same API group on one server now wait together after HTTP 429, 503 or 504.
Each response can pause the group for at most 180 seconds. If the call
deadline cannot cover the pause or the recovery request, `upstream_unavailable` names
the service in `surface`. `retryAfter` gives the remaining pause rounded up to whole
seconds, at least `"1"` even while a recovery request is in flight. A configured
rate wait that cannot fit returns `bound_exceeded` with `bound: deadline`. Neither returns
partial content. Governed stateful HTTP refuses a fifth open session for the same verified
principal on that server with HTTP 503. Existing sessions continue.

## Upgrade

Before starting governed HTTP set `NCI_SIP_EVS_STARTS_PER_SECOND`,
`NCI_SIP_CADSR_STARTS_PER_SECOND` and `NCI_SIP_SSIS_STARTS_PER_SECOND`. Divide each total
among all sending servers and jobs, including rollout overlap. CLI, stdio and
trusted-local HTTP still allow unset rates. See [settings](../QUICKSTART.md#settings).
Embedded governed servers must share one limiter among all clients of each API group.
Controlled HTTP providers should open connections with `on_start.timeout_seconds` after
admission, not the setup timeout passed to `exchange`.

## Security

API rates, pauses and session caps apply per server, even when several servers run in one
process. They do not replace gateway quotas or upstream enforcement.
