# Retain the origin of accounting refusals

## Changes for users

Controlled acceptance callers retain sanitized accounting-refusal origins in `failed.detail`
and final failure notes. Available source, process/thread and heartbeat observations identify
category-other refusals. SQLite contention records acquisition-site observations of in-process transaction holders,
or explicitly reports an unobserved holder; this is not cross-process lock discovery.

The first refusal remains authoritative. No timeout, retry, heartbeat freshness or admission
rule changes. These diagnostics do not establish or fix the intermittent failures tracked in #771.

## Upgrade

No action required.

## Security

No security fixes in this release. Diagnostic fields exclude upstream content, credentials,
exception messages and private file paths.
