# Apply the documented caller-facing contracts

## Changes for users

Concept operations refuse unusable identifiers before platform access. Supported opaque
identifiers remain unchanged. Affected errors provide stable guidance for the caller's
next step.

## Upgrade

For `invalid_request`, correct the reported argument and retry. Otherwise, no action required.

## Security

Improved enforcement of the existing caller-facing safety requirements.
