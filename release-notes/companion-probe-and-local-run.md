# A separate health check port for the local companion

## Changes for users

The companion keeps all eight client connections available on port 8081 even when
rootless Podman presents browser connections as coming from loopback. The health check
uses port 8082 inside the container. Compose does not publish that port.

The documentation keeps its current major version of Mermaid for diagrams. Minor and
patch updates remain eligible.

The Local run workflow checks the monthly NCIt release once and fetches the sample
concepts in one batch. The requests share a correlation ID and are at least five seconds
apart. Only index rows require the sample upload. Each index build uses those same EVS
responses. The commands you run locally still contact EVS directly.

MCP reports `internal_error` for a wrong type in a listed server field such as
`provenance.retrievedAt`. Unlisted fields, even new server fields, keep `upstream_unavailable`.
For answers with several shapes, the error can name a neighbouring field and use its code.

## Upgrade

If you already run the local Compose companion, rebuild `nci-si-docs:local` from a fresh
context as described in `docs/local-guide.md`. Then recreate `admin-ingress` with
`docker compose -f container/compose.local.yaml --profile companion up -d --no-deps --force-recreate admin-ingress`.
`--no-deps` leaves administration and its validation jobs running.
The old image does not listen on the new health check port.

## Security

No security fixes in this release.
