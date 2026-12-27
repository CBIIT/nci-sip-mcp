# Health checks of a local server no longer go through an HTTP proxy

## Changes for users

`nci-sip-install` now reaches the server it started on this computer also when `http_proxy` is set
and `no_proxy` does not name `127.0.0.1`. Before, it asked the proxy, got no answer and ended a
healthy server.

The health checks of the server image, of the documentation and administration images and of the
local compose file do the same, so a healthy container is no longer marked unhealthy behind a
proxy. Requests to EVS, caDSR and Shared SI use the configured proxy as before.

## Upgrade

No action required. An exception for `127.0.0.1` in `no_proxy` that was set only for these checks
is no longer needed.

## Security

No security fixes in this release.
