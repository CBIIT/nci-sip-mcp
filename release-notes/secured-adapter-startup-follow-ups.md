# Secured fixture startup keeps its original deadline

## Changes for users

Secured fixture startup no longer shortens the health-probe deadline if the process is
descheduled before the probe. The furnished adapter reports a `workers-refused` startup
stage when its configured worker count exceeds one.

## Upgrade

No configuration changes. The furnished secured fixture adapter still requires one worker.

## Security

No security fixes in this release.
