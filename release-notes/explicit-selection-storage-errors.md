# Honest explicit release selection and private storage diagnostics

## Changes for users

An explicitly named content release no longer claims the configured discovery channel in
completion audit: `release.selected.channel` is absent, never null. Actual channels remain
in discovery, release-info, terminology tags and release metadata resources. Withdrawn
explicit cursors still look up a replacement through the configured channel.

Index storage failures use `internal_error` with a server-owned message and the existing next
step, rather than returning the database path or SQLite diagnostic text. The operator's
private JSON stderr diagnostic identifies the known file, exception type and correlation.

## Upgrade

No tool-argument or index migration is required. Audit consumers must treat missing channel
on an explicit pin as no alias selection. Operators locate storage failures through
`index_storage_failed.indexFile` on stderr, not by parsing error messages.

## Security

Addresses storage-error disclosure finding P8 in #673: local database paths and SQLite prose
no longer appear in MCP or CLI storage error records. The private diagnostic uses a typed
file attribute, not exception text, and passes through existing credential redaction.
No public error-detail key or diagnostic opt-out switch is added.
