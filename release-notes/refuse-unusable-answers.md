# Refuse unusable answers with the one error record

## Changes for users

A source that sends a field of the wrong type now gives the normal error record:
`upstream_unavailable`, a correlation ID and the name of the field. Before, tools such as
`get_concept`, `resolve_release` and `list_terminologies` answered with plain text and no record, and
the audit record said `internal_error`. A concept resource served the wrong type; it is now refused.

Answers with missing rows are errors and no longer empty successes. `get_concept_hierarchy` and
`get_concept_neighborhood` refuse a concept that EVS marks as having children (`leaf: false`) when
EVS sends none of them. `expand_value_set` refuses an expansion that holds neither members nor a
total; an expansion with `total: 0` is still an empty value set.

`resolve_stored_value` and `ground_value` refuse a GDC map that names another map set than
`NCIt_Maps_To_GDC`. Before, they gave its value the name of the verified map set.

A reply that holds `NaN` or `Infinity`, which are not JSON, is refused as invalid JSON.
`resolve_release` refuses a listed release whose version is not text; before, it turned such a version
into text in `alternatives`, for example `"nan"`.

A refusal repeats at most 256 characters of an argument, tool or prompt name the caller chose, then
`…`. A resource URI of more than 2,048 characters is `invalid_request` and is not repeated; under a
caller policy, a caller without the grant gets the usual `permission_denied` instead. Before, both
came back at full length, the URI twice.

Two error texts are corrected. When caDSR answers `get_form` with another form or version, the
message speaks of the item, not of a data element. When `resolve_release` finds no single current
release of a terminology other than NCIt, it no longer tells a caller who named no channel to name none.

The guides and tool descriptions no longer call the caDSR credential of this project staging-only: a
newly issued credential works with caDSR production, and staging still needs the NIH VPN.

`get_concept_mappings` refuses a map that names another concept of the same terminology as its source,
and a GDC map of another concept, as `resolve_stored_value` does. Before, it left them out without
a word. A map from another terminology into the concept is still left out.

Correction to the v0.62.0 note: it said that a concept map that names another source concept or
terminology is refused. That was too broad. Only `source`, `sourceCode` and `sourceTerminologyVersion`
are compared; a map whose label `sourceTerminology` names another terminology is not refused for it.

For operators: a stdio server that ignores SIGTERM, or runs as PID 1, keeps its configuration snapshot
while it goes on serving. Before, SIGTERM removed it and a second server could take the same path. The relay
of the local companion allows eight client connections and reserves one more for its container's
health probe, below the container's task limit.

## Upgrade

No action is needed for a client that handles both error codes: an unusable answer of a source is
`upstream_unavailable`, and a resource URI of more than 2,048 characters is `invalid_request`, or
`permission_denied` for a caller whose policy does not grant the resource.

## Security

No security fixes in this release.
