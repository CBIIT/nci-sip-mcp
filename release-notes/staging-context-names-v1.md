# Restore context listing on caDSR staging

## Changes for users

`list_contexts` uses `/NCILovAPI/1.0/api/v1/context_names` on staging and identifies that path
in its provenance. Production continues to use `/NCILovAPI/1.0/api/getContextNames`.

## Upgrade

No action required.

## Security

No security fixes in this release.
