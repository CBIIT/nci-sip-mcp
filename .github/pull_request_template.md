<!-- Use a Conventional Commit title, such as `fix(evs): ...`; squash with a blank commit body.
Link the issue's pre-PR HANDOFF in the PR body.
Follow AGENTS.md for required gates, review and exact-head clearance:
https://github.com/CBIIT/nci-sip-mcp/blob/main/AGENTS.md#how-work-is-done -->

## What changes

<!-- Use Closes #N only when this PR fully meets the issue's done-when; otherwise Part of #N. -->

## Release note

For a `feat`, `fix`, `perf` or breaking change: the added `release-notes/<slug>.md` fragment
(CONTRIBUTING.md, "Release notes"); otherwise "Not a releasing change".

## Acceptance outcomes

The `acceptance/expected/fixture.json` diff grouped by test function, with before and after counts,
or "No outcome moved". Explain any expected moves that did not occur.

## Mutation allowlist

For a legacy allowlist addition, link the issue record required by
[AGENTS.md](https://github.com/CBIIT/nci-sip-mcp/blob/main/AGENTS.md#how-work-is-done).
