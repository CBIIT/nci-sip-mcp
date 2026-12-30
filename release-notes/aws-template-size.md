# Verify AWS templates at the inline size limit

## Changes for users

The offline AWS template builder omits the trailing line break when the template itself
fills CloudFormation's 51,200-byte inline limit. You can pass the output directly to
`--verify` without trimming it.

## Upgrade

No action required.

## Security

No security fixes in this release.
