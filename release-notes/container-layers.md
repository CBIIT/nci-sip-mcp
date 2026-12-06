# Remove the server image's unused pip installer

## Changes for users

The server image no longer includes pip. The server, documentation and administration images
clean package-manager caches in the same layer that upgrades and installs their packages.

## Upgrade

Use the new image digest when updating a container deployment. No MCP client changes are required.

## Security

Removing runtime pip removes that installer as an attack surface, including its recorded
CVE-2026-13346 and CVE-2026-8643 findings. The High/Critical publication policy is unchanged.
