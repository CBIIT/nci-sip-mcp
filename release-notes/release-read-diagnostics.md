# Release record reads retain their failure causes

## Changes for users

Release publication retries a failed GitHub CLI release-record read once. If both reads fail,
the error includes their exit statuses and credential-redacted stderr, so operators can identify
the cause. Draft, asset, digest and tag checks still run before publication; the final edit is
not retried.

## Upgrade

No action required.

## Security

The new diagnostics redact GitHub CLI token environment values and GitHub-prefixed tokens.
