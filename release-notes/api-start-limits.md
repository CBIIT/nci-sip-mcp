# Share upstream request rates and pause on overload

## Changes for users

HTTP 429, 503 or 504 headers pause the API group on that server for up to 180 seconds.
New calls during the pause get `upstream_unavailable` at once.
`surface` names the service. `retryAfter` gives whole seconds rounded up, at least `"1"`.
The server uses padded `Retry-After` values for timing but does not show them in errors.
Only the original request can wait for one eligible retry, up to two seconds within its
call deadline. Deadline-free CLI operations such as index builds can wait up to 60 seconds
for that retry without increasing the attempt limit. A later rate refusal or deadline
expiry preserves the original overload status and any disclosable advice.
The full configured rate applies at startup. After a pause the allowance starts at one
and doubles each second up to that rate, regardless of results. With no rate set, a
single local user can retry without a rate limit as soon as the pause ends.

Each group allows eight upstream requests in flight. Excess requests get `bound_exceeded`
immediately with `concurrent_api_calls`. Without an overload, a rate wait beyond the call
budget gives `deadline`.
These refusals never return partial content.

Governed stateful HTTP refuses a fifth open session for the same verified principal on
that server with HTTP 503. Existing sessions continue.

## Upgrade

Before starting governed HTTP set `NCI_SIP_EVS_STARTS_PER_SECOND`,
`NCI_SIP_CADSR_STARTS_PER_SECOND` and `NCI_SIP_SSIS_STARTS_PER_SECOND`. Divide each total
among all sending servers and jobs, including rollout overlap. CLI, stdio and
trusted-local HTTP still allow unset rates. See [settings](../QUICKSTART.md#settings).
[AWS deployment profiles](../infra/aws/README.md) require `evsStartsPerSecond`,
`cadsrStartsPerSecond` and `ssisStartsPerSecond` as positive whole numbers.
Supplied clients must share one limiter at their group's configured rate.
Controlled HTTP providers use `on_start.timeout_seconds` after admission, including time
spent taking the lock. Call `on_start.on_headers` before reading the body.

## Security

API rates, pauses and session caps apply per server, even when several servers run in one
process. They do not replace gateway quotas or upstream enforcement.
