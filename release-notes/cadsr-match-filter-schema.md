# Clarify status filters in the MCP tool schemas

## Changes for users

The outer `filters` descriptions for `match_data_elements` and
`harmonize_data_dictionary` no longer imply that the server verifies returned
statuses. It passes workflow and registration statuses to caDSR CDE Match as
headers, without checking returned statuses against them. Requests and results
are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
