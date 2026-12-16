# Retire unsupported caDSR data element keyword search

## Changes for users

The MCP tool `search_data_elements` and CLI command `search-data-elements` have been removed.
caDSR confirmed that data element keyword search is outside its supported API.

## Upgrade

Remove calls to the retired tool and command. Use `get_data_element` with `questionText` for a
preferred question text, or `find_data_elements_for_concept` when you know the NCIt concept.
These routes do not perform keyword, semantic, or hybrid search.

## Security

No security fixes in this release.
