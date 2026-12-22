# Documentation server connection bursts

## Changes for users

The documentation server requests the platform listen backlog instead of a backlog of five.
More connections from a browser can wait to be accepted during a burst, subject to the
operating system's queue limit.

## Upgrade

No action required.

## Security

No security fixes in this release.
