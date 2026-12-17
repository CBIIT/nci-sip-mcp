# Preserve the release tag when retrying an image release

## Changes for users

When a release operator retries an image release, installer verification uses the existing
release tag. The retry no longer fails with a duplicate-tag error during installer verification.

## Upgrade

No action required.

## Security

No security changes.
