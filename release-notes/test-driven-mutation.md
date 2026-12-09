# Mutation evidence for changed tests

## Changes for users

Pull-request mutation checks now include production sites covered by added or changed tests,
even when no production file changes. The aggregate report lists each changed test's native
kills. A test with no kills requires an explicit, reviewer-judged exact-value configuration or
documentation-consistency reason; an empty catalogue alone cannot approve a test-only change.
Main-push and scheduled monitoring retain native mutation and integrity gates, but mark tests
without native call kills or reasons as `unverified` instead of reapplying the pre-merge PR-body
requirement. PR and manual-dispatch checks remain required.

## Upgrade

No action required for MCP clients. Contributors adding exact-value checks with no native kills
must list their test identities and reasons in the pull request as described in CONTRIBUTING.md.
After editing reasons, start a fresh run with a push or the optional branch-dispatch
`test_reasons` input; rerunning an existing run keeps its original event payload.

## Security

No security fixes in this release.
