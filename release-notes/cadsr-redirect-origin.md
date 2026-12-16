# Classify refused caDSR redirects by origin

## Changes for users

For a refused caDSR redirect, `upstream_unavailable` can now report `details.redirectTarget`
as `same_origin` or `different_origin`. An unusable target is marked in `details.withheld`;
an absent target adds neither field. Controlled transport refusals and other upstream surfaces
are unchanged.

This also carries forward the response-length fix from the unpublished v0.53.2 release (#1105).
Under CPython 3.14.11, the server rejects an unrepresentable upstream `Content-Length` at
framing and reports `upstream_unavailable`. The controlled transport rejects the response
without reading its body or retrying the request.

## Upgrade

No action required. Clients that inspect `details` can use the optional origin classification.

## Security

No security fixes in this release. Redirects are still never followed or retried, and the target
and raw response are not captured or disclosed by this diagnostic.
