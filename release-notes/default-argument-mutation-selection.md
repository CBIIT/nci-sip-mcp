# Select owning tests for untraceable parameter defaults

## Changes for users

Mutation runs select tests covering a named function or method's body when a parameter-default
mutation has no coverage on its own source span. This prevents a false `NO_TESTS` for
multiline default expressions. Ordinary sites and directly covered defaults keep their
existing selection. No `NO_TESTS` result is exempted, and verdict rules are unchanged.

## Upgrade

No action required. Rerun a previously blocked default-argument mutation with the corrected
gate; retain its earlier evidence rather than relabelling that result.

## Security

No security fixes in this release.
