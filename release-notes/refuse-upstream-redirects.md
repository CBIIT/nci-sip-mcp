# Refuse upstream redirects without dispatching hidden hops

## Changes for users

Every upstream 3xx response now returns `upstream_unavailable` after one entered attempt,
including same-origin redirects. JSON reads, match POSTs and caDSR export-listing reads never
follow the Location target, retry the redirect or rewrite the method. The furnished acceptance
launcher uses the same refusal policy. Other HTTP transports are unchanged.

## Upgrade

Check that configured EVS, caDSR and Shared SI base URLs address the platform's API directly;
the server no longer follows same-origin redirects to reach it. With the ordinary server
transport, a refused response retains its HTTP status and attempt count in the existing
error details and per-attempt diagnostics.
No input, error-code or completion-telemetry field is added.

## Security

No security fixes in this release. Existing credential confinement and redaction remain in
force; upstream Location values are not copied into returned messages.
