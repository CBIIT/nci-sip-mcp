# Update the shared Amazon Linux base image

## Changes for users

The server, documentation and validation companion images, and the dependency resolver,
now use one updated Amazon Linux 2023 base digest. Package upgrade/install policy, image
permissions, external model/index handling and MCP contracts are unchanged.

## Upgrade

Rebuild or pull the updated images. Existing external model and index assets need no migration.

## Security

After the vulnerability database update on 5 December 2026, documentation and validation
companion images built from the previous base each reported 21 High findings in glibc,
gpgme, krb5-libs, python3, python3.14 and sqlite-libs. Those findings were open in builds
from the old base between that database update and this base change; the database update
changed the reported findings, not when the vulnerabilities were introduced.

The reported CVEs were CVE-2026-84243, CVE-2026-129975, CVE-2026-107364,
CVE-2026-112319, CVE-2026-112320, CVE-2026-112321, CVE-2026-112322,
CVE-2026-112323, CVE-2026-119079, CVE-2026-71199, CVE-2026-71200,
CVE-2026-115791, CVE-2026-15310 and CVE-2026-119586.

This change replaces the shared base digest without weakening the image publication gate:
High and Critical findings still block publication, whether a fix is available or not.
