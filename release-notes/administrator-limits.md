# Configure call, session and API overload limits

## Changes for users

Administrators can set concurrent calls per process and per API group, tool starts per
second, governed HTTP sessions per principal, and minimum and maximum overload pauses.
Admission errors report the configured limit. A new `api_pause_capped` warning tells
operators when the server shortens an API's requested pause.

## Upgrade

Defaults are unchanged. If you supply clients or a context, their API limits must match
the server settings on every transport. See the QUICKSTART administrator limits before
changing a setting or its optional AWS profile field.

## Security

No security fixes in this release.
