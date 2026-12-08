# Graph-derived data element names require a unique label

## Changes for users

`find_data_elements_for_concept` and `ground_value` now include `dataElement.longName`
only when the Shared SI graph holds exactly one distinct label for that public ID.
Repeated rows with the same label still return that label unchanged. Multiple distinct
labels leave the name absent instead of selecting one with `MIN`.

## Upgrade

Callers relying on `dataElement.longName` being present must accept its absence.
Refresh any cached output schema that still requires the field.
The public ID remains available. A unique graph label makes no current-version claim;
call `get_data_element` with an explicit version when a version's name is needed.
caDSR API and crosswalk names are unchanged.

## Security

No security fixes in this release.
