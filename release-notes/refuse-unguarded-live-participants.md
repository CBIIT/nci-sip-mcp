# Refuse unguarded live participants before acquisition

## Changes for users

Live acceptance preparation and more than one live worker now refuse before acquiring
processes, listeners or requested reports. Live stdio benchmarking also refuses: every case
opens separate cold and warm sessions, even with one repetition. Each message names its
route and #480; existing report bytes are preserved.

Fixture runs, serial live acceptance without preparation, the Local run workflow and HTTP
benchmark client budgeting are unchanged. Guard adoption is deferred until the parallel live
workflow is re-enabled or a named caller needs parallel live traffic.

## Upgrade

Use fixture benchmarking. For separately authorized live acceptance, run serially without
preparation; re-enabling the old parallel prepared workflow requires a serial replacement
or shared guards. No MCP tool or response migration is required.

## Security

Unguarded live participant routes now fail before acquisition. No new live access, request
grants, credentials or workflow permissions are enabled.
