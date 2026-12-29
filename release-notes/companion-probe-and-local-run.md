# A separate health check port for the local companion

## Changes for users

The companion keeps all eight client connections available on port 8081 even when
rootless Podman presents browser connections as coming from loopback. The health check
uses port 8082 inside the container. Compose does not publish that port.

The documentation keeps its current major version of Mermaid for diagrams. Minor and
patch updates remain eligible.

The Local run workflow checks the monthly NCIt release once and fetches the sample
concepts in one batch. Each index build uses those same EVS responses. The commands
you run locally still contact EVS directly.

## Upgrade

No action required.

## Security

No security fixes in this release.
