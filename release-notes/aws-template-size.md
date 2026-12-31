# AWS template checks and retry timing after overload

## Changes for users

The offline AWS template builder omits the trailing line break when the template itself
fills CloudFormation's 51,200-byte inline limit. You can pass the output directly to
`--verify` without trimming it.

AWS preflight now names both fields when the API concurrency cap exceeds the process
cap or the minimum pause exceeds the maximum.

If the server receives `Retry-After` but cannot finish reading the overload response,
it keeps the advised wait before retrying the original request (this affects retry
timing only when `NCI_SIP_API_MAX_PAUSE_SECONDS` is below 60).

## Upgrade

No action required.

## Security

No security fixes in this release.
