# Update Amazon Linux expat in container images

## Changes for users

The server, Admin and Docs image builds use Amazon Linux 2023.12.20261210, which ships
`expat` `2.11.0-1.amzn2023.0.1`.

## Upgrade

Redeploy using the updated image for each container you run. No configuration changes are required.

## Security

The updated `expat` addresses CVE-2026-102633, CVE-2026-113351, CVE-2026-115506,
CVE-2026-117610, CVE-2026-118370, CVE-2026-124317, CVE-2026-128241, CVE-2026-137992,
CVE-2026-139881, CVE-2026-141595, CVE-2026-76641, CVE-2026-76956, CVE-2026-77214
and CVE-2026-93990.
