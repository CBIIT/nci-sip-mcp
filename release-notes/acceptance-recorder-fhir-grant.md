# Refuse ungoverned recording and match licensed FHIR requests

## Changes for users

Every `acceptance-record` invocation, including `--help`, now refuses with exit status 2
before contacting a service or changing fixtures.
Selective recording remains deferred to #449; existing recordings and local fixture
crafting are unchanged. The existing EVS FHIR grant now includes the configured EVS
licence header at its selected FHIR destination, matching the server's request.

Live preparation, parallel acceptance and stdio benchmarking remain unbudgeted in
aggregate; their defaults and limits are documented. Live parallel admission is unchanged.

## Upgrade

Do not use `acceptance-record` to refresh fixtures until selected recording is delivered.
No action is required for fixture runs or local crafting.

## Security

The recorder can no longer treat historical manifest origins as live execution permission.
The FHIR correction retains the existing destination checks and adds no permitted origin.
