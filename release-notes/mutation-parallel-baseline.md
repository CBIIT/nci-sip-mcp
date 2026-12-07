# Restore mutation measurements after source changes

## Changes for users

The mutation monitor and focused mutation command run their clean unit baseline on four
workers, matching the existing harness and fixture baseline route. Individual mutant runs
remain serial. This removes the serial unit-baseline bottleneck that prevented the monitor
from reaching mutation outcomes after source changes.

## Upgrade

No MCP client or configuration changes are required. The existing 1,800-second per-domain
baseline timeout is unchanged.

## Security

No authorization or publication policy changes. Baseline failures remain infrastructure
failures, not mutation kills.
