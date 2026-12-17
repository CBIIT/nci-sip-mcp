# HTTP fixture suite cancellation responds to SIGTERM

## Changes for users

The HTTP fixture acceptance runner handles SIGTERM while waiting for its owned test suite and reaps the suite before propagating the interruption. Normal runs still have no suite time limit, and report checks and exit codes are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
