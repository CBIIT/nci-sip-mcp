# Update expat in the Amazon Linux container images

## Changes for users

The Server, Admin and Docs container builds use Amazon Linux `2023.12.20261218.1`
and require `expat` `2.11.0-1.amzn2023.0.2` or later.

## Upgrade

Redeploy each container you run with its updated image. No configuration changes are required.

## Security

The updated `expat` addresses CVE-2026-141596, documented in
[ALAS2023-2026-3657](https://alas.aws.amazon.com/AL2023/ALAS2023-2026-3657.html).
