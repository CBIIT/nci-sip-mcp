# Reserve held validation job IDs

## Changes for users

If the local validation dashboard prunes a job but keeps its held workspace, submitting the
old form now returns a conflict instead of queuing another job. This protection survives a
controller restart. Open a fresh run form to start a new job. Existing held evidence is unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
