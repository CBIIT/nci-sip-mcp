# Mutation timeout child cleanup

## Changes for users

Mutation test timeouts now unwind pytest fixtures so SDK stdio children finish cleanup before
their scratch snapshot is removed. Cleanup errors still fail the mutation gate.

## Upgrade

No action required.

## Security

No security fixes in this release.
