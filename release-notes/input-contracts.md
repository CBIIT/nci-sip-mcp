# Apply the documented caller-facing contracts

## Changes for users

Concept operations refuse unusable caller identifiers before platform access. Supported opaque
identifiers remain unchanged. Affected errors provide stable guidance for the caller's
next step. When a detail is unavailable, the error says so without supplying a replacement
value. Unusable returned records fail closed. Current-state queries are explicitly separate
from facts of the failed call.

## Upgrade

For `invalid_request`, correct the reported argument and retry. Otherwise, no action required.

## Security

Improved enforcement of the existing caller-facing safety requirements.
