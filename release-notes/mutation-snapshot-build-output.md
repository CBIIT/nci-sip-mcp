# Mutation snapshots tolerate parallel wheel builds

## Changes for users

Mutation snapshots exclude transient PDM build output, preventing copy failures when a parallel
wheel build removes its `.pdm-build` directory.

## Upgrade

No action required.

## Security

No security fixes in this release.
