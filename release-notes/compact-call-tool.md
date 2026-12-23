# Opt-in compact MCP dispatch

## Changes for users

The typed MCP tools remain the default. Opt-in compact mode exposes `call_tool` and is
incomplete until tool search ships. Callers need an exact name from the typed tool reference.

## Upgrade

No action is required. Set `NCI_SIP_MCP_TOOL_MODE=compact` only for an endpoint intended
for compact callers.

## Security

Secured compact calls need explicit wrapper and target grants. The usual target and
dependency checks still apply; host approval of the wrapper does not replace them.
