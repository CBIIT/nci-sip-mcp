# Mutation snapshots tolerate parallel builds and cache publication

## Changes for users

Mutation snapshots exclude transient PDM build output and Hypothesis caches, preventing copy
failures when parallel tests remove `.pdm-build` or publish cache files by renaming them.

## Upgrade

No action required.

## Security

No security fixes in this release.
