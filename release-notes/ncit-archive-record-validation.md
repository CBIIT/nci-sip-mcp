# Validate NCIt release archive records

## Changes for users

`index-build` now refuses an archive with a missing, ambiguous or non-NCIt release header, a class whose NHC0 code differs from its identifier, or a separate description for an existing class. It preserves valid `owl:deprecated` boolean values, including `true`, `false`, `1` and `0`; invalid values are refused instead of dropped.

## Upgrade

No upgrade step.

## Security

No security fixes in this release.
