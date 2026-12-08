# Provisional nested matching-value limits

## Changes for users

`harmonize_data_dictionary` accepts at most ten sample values per column;
`match_data_elements` accepts at most ten permissible values per entity. These are separate,
provisional owner-selected work limits, not measured platform capacities or deadline
guarantees. Oversized lists fail with `invalid_request` naming the nested parameter before
any upstream call, never silent truncation. Omitted and empty lists keep their meaning;
vmMatch batching is unchanged.

## Upgrade

Callers sending more than ten values in either nested list now receive `invalid_request`.
Explicitly select the values to submit; the server does not select or truncate them. Refresh
cached tool input schemas to receive `maxItems: 10`. Reassessment after response-time
improvement is tracked in #797.

## Security

No security fixes in this release.
