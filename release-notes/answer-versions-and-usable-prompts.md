# Answers keep the version that matched, and secured servers offer only usable prompts

## Changes for users

`get_data_element` with `questionText` now reads only a version that caDSR returned for that
question. Before, it found the data element by its question and then read the latest version, whose
question could be a different one. Without `version`, the highest matching version is returned. With
`version`, that version must be among the matches; otherwise the answer is `not_found`. When several
data elements match, the error still names their public ids, now only those that have the requested
version.

`expand_value_set` now also checks the release that EVS names on each member. If one member names
another release than the one requested, the answer is `release_mismatch` without members, even when
that member is outside the requested page. Members without a release are accepted as before, once
the value set itself names the requested release.

On a server with caller permissions, a prompt is listed and can be fetched only when the caller can
use every tool it names, including the permissions those tools always need. Before, a caller could
fetch a prompt with a step that was then refused. Nobody gains or loses access to a tool.

## Upgrade

No action required for most clients. A client that sends `questionText` with a `version` must
expect `not_found` when that version does not have the question; use `publicId` to read a version
regardless of its question. If a prompt disappears from a caller's list, grant the additional
permissions named in the caller permissions guide.

## Security

No security fixes in this release.
