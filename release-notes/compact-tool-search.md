# Compact MCP tool search

## Changes for users

The opt-in compact MCP surface is complete: `search_tools` finds permitted targets and their
exact schemas, and `call_tool` invokes them with typed arguments. Typed tools remain the default.

## Upgrade

No action is required. Existing compact endpoints now list both operations.

## Security

Secured callers need a separate `search_tools` grant. Search results confer no execution permission.
