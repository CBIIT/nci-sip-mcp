# Unknown tool names in refusal diagnostics

## Changes for users

When MCP refuses invalid correlation metadata, `call_failed` and `call_completed` now use
the same tool identity. Visible tool names stay literal, and the caller's error reply is unchanged.

## Upgrade

No action required.

## Security

Audit privacy correction (A6.4, #1289): the refusal warning hashes unknown tool names instead
of recording caller-supplied names in clear text.
