# Companion worker cleanup on macOS

## Changes for users

The Companion preserves a worker's exit or cancellation outcome when macOS denies a signal
to a process group that contains only exited workers waiting to be reaped.

## Upgrade

No configuration or image dependency changes are required.

## Security

Cleanup retains the owned leader through group cleanup. A denial for a live or
unverified group remains an error; cleanup never signals a PID discovered by inspection.
