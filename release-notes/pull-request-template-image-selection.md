# Avoid image builds for pull-request-template-only changes

## Changes for users

Pull requests that change only the tracked `.github/pull_request_template.md` no longer
build the server and companion images. Existing upper-case template handling is unchanged;
unrelated lookalike paths still select both builds. MCP tools and responses are unchanged.

## Upgrade

No action required.

## Security

No security fixes in this release. Dependency checks and unknown-path fail-safe selection
are unchanged.
