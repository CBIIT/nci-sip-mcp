# Handle successful zero-match vmMatch groups

## Changes for users

`match_value_meanings` no longer rejects a group that omits `matches` when caDSR explicitly
returns the string `numberOfMatches: "0"` and `apiResponse.type: "S"`. Other values' matches
remain in source order; an all-unmatched call returns empty matches with provenance. Every
other omission and every present malformed match list remains an upstream error. Dictionary
sample-value alignment uses the same rule. No input tags or new result fields are added.

## Upgrade

No action required.

## Security

No security fixes in this release.
