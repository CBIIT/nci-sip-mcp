# Incomplete or contradictory upstream replies are refused

## Changes for users

When EVS sends something other than a list where a concept's synonyms, definitions, properties,
children, parents, roles or associations belong, the call now fails with `upstream_unavailable`.
Before, an empty object, an empty text, `false` or `0` in that place was read as an empty list, so
`expand_cohort` could keep a code that a role excludes, and an index build could store a concept
without its synonyms. No recorded EVS reply has this form.

A caDSR reply that caDSR itself marks as aborted now fails with `upstream_unavailable`, as one marked
as an error already did. Before, an aborted reply with an empty list was read as "nothing found". No
recorded caDSR reply has this mark.

An HTTP request body in UTF-16 or UTF-32 is refused with status 400; send UTF-8, as JSON between
systems is defined. Protocol 2025-11-25 already refused both. A UTF-8 byte order mark is
treated as before.

On macOS, `nci-sip-install` now also finds a program that listens on port 8000 of all addresses. It
reports the port as BLOCKED. Before, it saw only a listener on the loopback address itself.

When EVS sends one concept twice in one batch reply, `expand_cohort`, `get_concept_neighborhood`,
`get_concept_hierarchy`, `traverse` and `index-sample` now fail with `upstream_unavailable`, as
`get_concepts` and `index-build` already did. Before, the last of the two counted.

The `lookup` command refuses an EVS reply about another concept than the one asked for, also as
`upstream_unavailable`.

In the result of the `traverse` command, `preferred_name`, `source_name` and `target_name` are absent
when EVS gave no name. Before, they held an empty text.

A list that EVS or caDSR sends as `null` now means "no entries" everywhere, exactly like a list they
leave out. Before, some tools refused it, and `get_concept` could pass the `null` on. The match groups
of caDSR's value matching keep their stricter rule. The report of `index-build` has a new field,
`nullLists`: how many synonym, definition and property lists EVS sent as `null`.

`get_code_map`, `resolve_stored_value` and `ground_value` now show the `beginDate` and `endDate` that
caDSR gives a value of the CRDC crosswalk. Values that have ended are still returned; check `endDate`
before you use one.

`expand_cohort` now shows `active` and `status` of the concept you asked about. Before, the cohort of
a retired concept looked like that of a current concept without descendants.

`get_concept_neighborhood` and the `traverse` command now return each relation once.
Before, a relation that EVS lists at both of its concepts came twice when both were read, and each
copy used up the limit of edges.

The description of `expand_cohort` now says that an exclusion withholds only the code it names: that
code's descendants stay in the cohort. The behaviour is unchanged.

Edges now carry the `group` that EVS gives a role. Recorded replies have it at the concept
that has the role, not at the target, so an edge read only from the target may lack it.

## Upgrade

If you read the result of the `traverse` command, treat the three names as optional fields.

## Security

The checks of HTTP request bodies are stricter. No advisory or CVE identifier exists.
