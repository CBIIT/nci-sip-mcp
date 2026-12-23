# Refuse compact searches when caller policy expires

## Changes for users

If caller policy expires before a compact search starts in its worker, `search_tools` now
returns `permission_denied` instead of an empty successful result. With current policy, hidden
or unknown schema names still return an empty success.
The advertised search output schema now distinguishes summary rows from complete schema pairs;
successful response payloads are unchanged.

## Upgrade

No action required. If a call is refused, contact the service operator to review your access.

## Security

Compact search now checks its grant again when its worker starts, as typed tools already do.
