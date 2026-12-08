# Preserve complete concept bindings in crosswalk matches

## Changes for users

Every CRDC `resolve_stored_value` match now includes the complete upstream `conceptCode`,
including compound bindings such as `C15388:C20821`. A query matches a whole colon-separated
component, never a substring; matching a component does not assert equivalence to the compound.
Standalone bindings remain unchanged. `ground_value` carries the same stored-value records.

## Upgrade

Clients with a pinned response schema should refresh it for the CRDC `conceptCode` field.
No server configuration or data migration is required. GDC stored values and
`get_concept_for_permissible_value` are unchanged.

## Security

No security fixes in this release.
