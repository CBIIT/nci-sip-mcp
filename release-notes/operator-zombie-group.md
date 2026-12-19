# Companion worker cleanup on macOS

## Changes for users

The Companion preserves a worker's exit or cancellation outcome when macOS denies a signal
to a process group that contains only exited workers waiting to be reaped.

If a worker signal is denied and closing its lifeline fails, the Companion marks that job
unavailable and continues the queue once the worker has been reaped.

## Upgrade

No action required.

## Security

No security fixes in this release.
