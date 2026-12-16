# Report unrepresentable upstream response lengths as upstream errors

## Changes for users

When an upstream HTTP response declares a length Python cannot represent, the server returns
a structured `upstream_unavailable` error instead of accepting the body or returning an
unexpected tool error. The controlled acceptance transport also rejects the frame without
reading its body or retrying the request.

## Upgrade

No action required.

## Security

No security fixes in this release.
