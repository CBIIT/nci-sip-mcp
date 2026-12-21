# Page through EVS mapset entries

## Changes for users

Use `list_mapset_entries` with a code from `list_mapsets` to read one unfiltered
page. Continue with `nextCursor` and the same applied arguments. The returned
mapset version is not an NCIt release. Restart without a cursor if the mapset
version changes between pages.

## Upgrade

No action required.

## Security

No security fixes in this release.
