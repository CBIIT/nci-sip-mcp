# Verify AWS templates and preserve retry timing after interrupted responses

## Changes for users

The offline AWS template builder omits the trailing line break when the template itself
fills CloudFormation's 51,200-byte inline limit. You can pass the output directly to
`--verify` without trimming it. AWS preflight now names both fields when the profile's
concurrency or pause limits conflict.

If a controlled HTTP connection breaks while reading an overload response, the server
keeps the status and retry advice it already received. A shorter shared pause does not
cause the original request to retry early.

## Upgrade

No action required.

## Security

No security fixes in this release.
