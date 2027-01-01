# Validate NCIt release archive records

## Changes for users

`index-build` now refuses an archive with a missing, ambiguous or non-NCIt release header, a class without exactly one `NHC0` code matching its identifier, or a separate description for an existing class. It preserves valid `owl:deprecated` boolean values, including `true`, `false`, `1` and `0`, and refuses invalid values or duplicate assertions instead of choosing one by file order.

## Upgrade

No upgrade step.

## Security

No security fixes in this release.
