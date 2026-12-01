<!-- Use a Conventional Commit title, such as `fix(evs): ...`; squash with a blank commit body.
Post one review table in the PR after CI: area, finding and resolution (see AGENTS.md).
Merge only after all triggered workflows pass and the owner clears the named head commit. -->

## What changes

<!-- Use Closes #N only when this PR fully meets the issue's done-when; otherwise Part of #N. -->

## Release note

For a `feat`, `fix`, `perf` or breaking change: the added `release-notes/<slug>.md` fragment
(CONTRIBUTING.md, "Release notes"); otherwise "Not a releasing change".

## Acceptance outcomes

The `acceptance/expected/fixture.json` diff grouped by test function, with before and after counts,
or "No outcome moved". Explain any expected moves that did not occur.

## Mutation allowlist

Before: · After: <!-- Link owner approval for any increase. -->
