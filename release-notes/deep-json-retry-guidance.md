# One retry instruction for deeply nested upstream errors

## Changes for users

When an upstream HTTP error body exceeds JSON nesting limits, the error message now says “Retry later.” once instead of twice. The error code and details are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
