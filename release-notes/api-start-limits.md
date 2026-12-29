# Share upstream request rates and pause on overload

## Changes for users

Calls to the same API group now wait together after HTTP 429, 503 or 504. If the call
deadline cannot cover the pause or the recovery request, `upstream_unavailable` names
the service in `surface`. `retryAfter` gives the remaining pause rounded up to whole
seconds, or `"0.05"` seconds before rechecking a recovery request in flight. A configured
rate wait that cannot fit returns `bound_exceeded` with `bound: deadline`. Neither returns
partial content. Governed stateful HTTP refuses a fifth open session for the same verified
principal with HTTP 503. Existing sessions continue.

## Upgrade

Before starting governed HTTP set `NCI_SIP_EVS_STARTS_PER_SECOND`,
`NCI_SIP_CADSR_STARTS_PER_SECOND` and `NCI_SIP_SSIS_STARTS_PER_SECOND`. Divide each total
among all sending processes, including rollout overlap and index jobs. CLI, stdio and
trusted-local HTTP still allow unset rates. See [settings](../QUICKSTART.md#settings).

## Security

Limits and pauses are local to the process. They do not replace gateway quotas or upstream
enforcement.
