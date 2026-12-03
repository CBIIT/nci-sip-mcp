# Apply the documented caller-facing contracts

## Changes for users

- Concept operations return `invalid_request` for unusable `code` values before platform
  access. Supported opaque identifiers remain unchanged.
- `release_mismatch` may omit `details.served` when the served release cannot be verified.
  Its message names a next step, including `resolve_release` or `resolve_registry_release`
  for current state, not the state of the failed response.
- `upstream_unavailable` may omit `details.retryAfter` when retry timing cannot be verified.
  Repeat the original call for updated server guidance; no replacement wait interval is supplied.
- Relationship error messages no longer list codes. Unusable returned records fail closed.

## Upgrade

Clients must tolerate absent `details.served` and `details.retryAfter`; do not assume those
details accompany every error of the corresponding code. Follow the message's next step.
For `invalid_request`, correct the reported argument and retry.

## Security

Improved enforcement of the existing caller-facing safety requirements.
