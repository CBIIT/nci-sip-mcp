# Validate indexed retrieval timestamps

## Changes for users

Indexed concepts now omit a stored retrieval time that is missing, blank, nontext, date-only,
without a time zone, or otherwise invalid, and include a warning rather than substituting a new
time. Live concept results continue to include their retrieval time.

## Upgrade

No action required.

## Security

No security fixes in this release.
