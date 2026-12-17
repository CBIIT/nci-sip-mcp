# Clarify CDE Match status filters

## Changes for users

The input schemas and documentation for `match_data_elements` and
`harmonize_data_dictionary` now explain that the server passes `workflowStatus`
and `registrationStatus` unchanged to caDSR CDE Match as headers. The server
does not check returned statuses against those filters. Requests and results
are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
