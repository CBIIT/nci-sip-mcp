# Mutation monitoring uses sharded baseline runners

## Changes for users

Mutation monitoring no longer puts a whole growing self-test suite under one baseline timeout.
It reuses the existing unit and self-test partitions on separate runners, then imports their
complete same-run coverage before mutation. Empty catalogues skip baseline execution. Failed
or missing baseline evidence remains an infrastructure failure, not a fallback or clean result.
Execution caps and serial tests within each mutant are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
