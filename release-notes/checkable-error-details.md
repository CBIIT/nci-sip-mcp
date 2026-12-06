# Checkable error details and explicit omissions

## Changes for users

Release-mismatch errors preserve every checkable served-release element, even when another
element is unusable. Upstream-unavailable errors preserve complete RFC 9110 Retry-After
values unchanged, including HTTP-date spellings and leap seconds.

The optional details.withheld list names declared keys whose received values were wholly
or partly withheld. Missing upstream values are distinct from withheld values. Completion
audit records name the same keys, never their withheld values. caDSR registry identifiers
remain withheld because the published contract states no identifier form.

## Upgrade

Clients may inspect details.withheld for omitted details; older clients can ignore it.
Retry-After values with surrounding whitespace are now withheld because they do not match
the stated complete-value form. Retry scheduling and error codes are unchanged.

## Security

No security fixes in this release. Existing credential checks still apply to error details;
the new marker contains declared key names only.
