# Refuse answers of another origin, resolve every terminology, and stop cleanly

## Changes for users

**Changed output schema:** the field `channel` of `resolve_release` is now optional. EVS gives only
NCIt release channels, so for every other terminology the answer leaves `channel` out. NCIt answers
are unchanged. With this, `resolve_release` names the current release of every terminology EVS lists;
it refused all but NCIt.

Answers are now refused where they silently named the wrong thing:

- A hierarchy link or descendant that names another release than the one asked for is
  `release_mismatch`; one that names another terminology is `upstream_unavailable`.
- For an outbound concept map, including one for stored GDC values, the server refuses the answer
  with `upstream_unavailable` if `source` (not the `sourceTerminology` label) names another
  terminology or `sourceCode` names another concept, and with `release_mismatch` if
  `sourceTerminologyVersion` names another release.
  `get_concept_mappings` leaves out an inbound map from another terminology to the requested
  concept without refusing the answer.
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

Under a caller policy, a refused prompt, resource or listing is now JSON-RPC error `-32010`. It was
`-32001`, which the MCP SDK uses for a request timeout. The error record in `data` is unchanged.

`resolve_stored_value` for the GDC no longer advises a retry when EVS does not know the concept
code; it advises to check the code. The error code stays `upstream_unavailable`.

Tool and prompt texts are corrected: example values work, `typeahead` is a prefix match that is not
limited to the name, the lexical `matchedOn` is the EVS highlight with `<em>` markup, and the CRDC
alignment prompt says what to do with joined concept codes. The output schemas of
`get_concept_hierarchy`, `get_concept_neighborhood` and `resolve_retired_code` declare the `leaf`
field these tools already returned.

The guide and the specification now say that a concept can appear twice when EVS changes the
order of a search between two pages, and that the wait after a rate limit covers one request,
not all callers.

For operators: `nci-sip-install stop` waits up to 60 seconds and adds `"forced": true` when it
had to kill the server. A damaged embedding model is one startup diagnostic. SIGTERM ends
a container start while the model loads, with exit code 143, and removes the configuration
snapshot. The embedding provider may be written in any case. One idle connection to the
companion relay no longer blocks the others.

## Upgrade

The output field `channel` of `resolve_release` is now optional: a client that requires it must
accept answers without it for terminologies other than NCIt. A client that recognises a refused
prompt or resource by the number `-32001` must accept `-32010`, or better read `data.error.code`. A
client that parses the result of `nci-sip-install stop` can meet the additional `forced` field.

## Security

No security fixes in this release.
