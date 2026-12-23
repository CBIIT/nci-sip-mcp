# Declare mapset entry provenance in the MCP schema

## Changes for users

The `list_mapset_entries` output schema now declares required provenance on
each entry, without an NCIt release. Entries still carry their upstream EVS
fields. The returned data is unchanged.

## Upgrade

No action required. Clients that generate types from `tools/list` can refresh
them to see the provenance field.

## Security

No security fixes in this release.
