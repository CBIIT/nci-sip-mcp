# Smaller repairs from an internal review

## Changes for users

`get_concept_for_permissible_value` now shows the `beginDate` and `endDate` that caDSR gives the value,
in `permissibleValue` of each entry of `derivations`. Values that have ended are still found; check
`endDate` before you use one. An ended and a current row of the same value are now two entries.

## Upgrade

Nothing to do.

## Security

No advisory or CVE identifier exists.
