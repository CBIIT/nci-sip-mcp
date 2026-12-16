# Date standalone concept lookup results by their producing response

## Changes for users

`find_data_elements_for_concept` now gives data-element uses and permissible-value uses the
`retrievedAt` of their own graph response. An optional permissible-value read no longer
changes the data-element timestamp. Paging, cursor validity and provenance URLs are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release.
