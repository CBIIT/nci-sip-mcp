# Share upstream request rates and pause on overload

## Changes for users

Calls to the same API group now wait together after HTTP 429, 503 or 504. A rate or pause
wait that cannot fit the call deadline returns `bound_exceeded` with `bound: deadline`,
never partial content. Governed stateful HTTP refuses a fifth open session for the same
verified principal with HTTP 503. Existing sessions continue.

## Upgrade

Before starting governed HTTP set `NCI_SIP_EVS_STARTS_PER_SECOND`,
`NCI_SIP_CADSR_STARTS_PER_SECOND` and `NCI_SIP_SSIS_STARTS_PER_SECOND`. Divide each total
among all sending processes, including rollout overlap and index jobs. CLI, stdio and
trusted-local HTTP still allow unset rates. See [settings](../QUICKSTART.md#settings).

## Security

Limits and pauses are local to the process. They do not replace gateway quotas or upstream
enforcement.
