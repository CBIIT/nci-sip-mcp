# Retry upstream reads at most once; do not replay caDSR Match POSTs

## Changes for users

GETs and Shared SI SELECT queries get at most one automatic retry for eligible failures.
CDE Match and vmMatch POSTs do not retry automatically. Calls that previously recovered on
a later attempt can now report the upstream error sooner. Timeouts and HTTP status reporting
keep their existing meanings; HTTP 504 is not a local socket timeout.

## Upgrade

The EVS REST and FHIR attempt default is now two. `NCI_SIP_EVS_MAX_ATTEMPTS=1` still opts out
of retries. Legacy values from three through ten remain accepted but are capped at two and
log a startup migration warning. Use `1` or `2` to remove that warning; configuration snapshots
show the requested and effective values.

## Security

No security fixes in this release.
