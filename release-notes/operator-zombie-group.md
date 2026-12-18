# Companion worker cleanup on macOS

## Changes for users

The Companion preserves a worker's exit or cancellation outcome when macOS denies a signal
to a process group that contains only exited workers waiting to be reaped.

## Upgrade

No action required.

## Security

No security fixes in this release.
