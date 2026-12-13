# Update Amazon Linux for glibc and libyaml fixes

## Changes for users

The server, documentation and validation companion images now use Amazon Linux
2023.12.20261209. The dependency resolver uses the same pinned base.

## Upgrade

Rebuild or pull the updated images. Existing model and index assets need no migration.

## Security

The new base provides glibc `2.34-231.amzn2023.0.8` for CVE-2026-136270 and
libyaml `0.2.5-5.amzn2023.0.3` for CVE-2026-44842.
