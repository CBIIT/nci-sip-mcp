# Select permitted fixture recordings without refreshing frozen evidence

## Changes for users

The acceptance recorder accepts explicit environment, surface and fixture selections under the
existing managed destinations and shared request budget. Complete preflight, failed-pin stop,
selected sample checks and staged publication preserve unselected and frozen evidence. Selected
local derivations reuse retained sources without fetching them. New recordings retain complete
body bytes and replay JSON scalar values correctly.

## Upgrade

Use the selected-recording guide before an independently approved recording run. There is no
implicit bulk selector or automatic re-pin. Select dependent fixture outputs and `manifest.yaml`
when its crafted digest must change. Existing fixtures and expected outcomes are not refreshed
by installing this release. Publication is atomic per file, not across files.

## Security

No security fixes in this release. Existing destination, authorization, supervision and budget
guards are reused; configured credentials and forbidden surfaces are refused. Implementing the
recorder does not authorize a live recording, credential use or a fixture refresh.
