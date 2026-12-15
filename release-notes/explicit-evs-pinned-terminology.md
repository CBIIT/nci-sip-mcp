# Explicit EVS releases reject invalid pinned terminology

## Changes for users

NCIt release resources and explicit Shared SI reads that resolve a served EVS release now
return `release_not_available` if EVS supplies a pinned path segment that does not qualify
the requested terminology. Valid upstream path spellings are preserved.

## Upgrade

No action required.

## Security

No security fixes in this release.
