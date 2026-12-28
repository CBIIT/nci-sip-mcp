# Give local MCP calls time to finish on shutdown

## Changes for users

The Docker run example and optional local MCP Compose service now allow 60 seconds before a forced shutdown, longer than the default 50-second call deadline.

## Upgrade

For existing deployments, set the container's stop grace longer than the configured call deadline. The server's HTTP drain is unchanged.

## Security

No security fixes in this release.
