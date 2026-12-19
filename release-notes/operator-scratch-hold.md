# Operator scratch retention after denied stop

## Changes for users

When a signal to an owned worker group is denied and the group is not proven to contain only
zombies, the local validation controller keeps the workspace even if the worker has been reaped.
The hold survives restart and pruning can still remove the job record. Proven zombie-only groups
and cancellations without a propagated denial still remove scratch normally. Remove a held
workspace manually only after confirming all its owned processes have stopped.

## Upgrade

No action required.

## Security

No security fixes in this release.
