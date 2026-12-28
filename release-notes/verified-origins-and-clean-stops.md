# Refuse answers of another origin, resolve every terminology, and stop cleanly

## Changes for users

`resolve_release` now names the current release of every terminology EVS lists; it refused all but
NCIt. EVS gives only NCIt release channels, so for the others the answer has no `channel`.

Answers are now refused where they silently named the wrong thing:

- A hierarchy link or descendant that names another release than the one asked for is
  `release_mismatch`; one that names another terminology is `upstream_unavailable`.
- A concept map that names another source concept is `upstream_unavailable`, and one that names
  another source release is `release_mismatch`. This also applies to stored GDC values. A map from
  another terminology into the concept is left out of its mappings.
- An empty search result for which EVS reports another release is `release_mismatch`, not
  "no results".
- A data element or form asked for without a version is refused when caDSR marks the answer as
  not the latest version.
- A caDSR export without a date of its own no longer takes the date of another file.

A hierarchy that runs out of time keeps the children it had already verified. An expired cursor
of a terminology without release channels, such as GO, now reports `cursor_expired` with
the current release. The advice for `release_mismatch` names `resolve_release` instead of a
retry. The refusal of a malformed correlation ID carries the private cache hint of every
other error. A caller policy whose expiry is not a number gives `permission_denied`.

For operators: `nci-sip-install stop` waits up to 60 seconds and adds `"forced": true` when it
had to kill the server. A damaged embedding model is one startup diagnostic. SIGTERM ends
a container start while the model loads, with exit code 143, and removes the configuration
snapshot. The embedding provider may be written in any case. One idle connection to the
companion relay no longer blocks the others.

## Upgrade

The output field `channel` of `resolve_release` is now optional: a client that requires it must
accept answers without it for terminologies other than NCIt. A client that parses the result of
`nci-sip-install stop` can meet the additional `forced` field.

## Security

No security fixes in this release.
