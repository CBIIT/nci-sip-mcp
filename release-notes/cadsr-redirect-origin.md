# Classify refused caDSR redirects by origin

## Changes for users

For a refused caDSR redirect, `upstream_unavailable` can now report `details.redirectTarget`
as `same_origin` or `different_origin`. An unusable target is marked in `details.withheld`;
an absent target adds neither field. Controlled transport refusals and other upstream surfaces
are unchanged.

## Upgrade

No action required. Clients that inspect `details` can use the optional origin classification.

## Security

No security fixes in this release. Redirects are still never followed or retried, and the target
and raw response are not captured or disclosed by this diagnostic.
