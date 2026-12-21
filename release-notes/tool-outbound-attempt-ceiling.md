# Cap outbound requests per tool call

## Changes for users

Each tool call can enter up to 200 upstream attempts across all origins, including retries,
release discovery and child calls. The next attempt is refused with `bound_exceeded` if no
earlier deadline or local bound stops it. Index operator commands are unchanged.

## Upgrade

No action required. If a call reaches the shared limit, ask for less work.

## Security

No security fixes in this release.
