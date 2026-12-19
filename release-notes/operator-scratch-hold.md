# Operator scratch retention after denied stop

## Changes for users

When a signal to an owned worker group is denied, the local validation controller keeps the
workspace even if the worker has been reaped. The hold survives restart and pruning can still
remove the job record. Cancelled jobs with no denied signal still remove scratch normally.
Remove a held workspace manually only after confirming all its owned processes have stopped.

## Upgrade

No action required.

## Security

No security fixes in this release.
