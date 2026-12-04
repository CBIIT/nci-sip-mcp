# Distinguish fixture-served answers from live upstream reads

## Changes for users

Items read from a configured upstream now report `provenance.servedBy: fixture` when
`NCI_SIP_UPSTREAM_MODE=fixture`, rather than incorrectly reporting `live`. Live-mode upstream
reads still report `live`; NCIt index content and lookup's index fallback still report `index`.
This applies to tools and resources, including the caDSR registry resource and traversal items.
Other provenance fields, error codes and output-schema value sets are unchanged.

## Upgrade

Clients that inspect `servedBy` must distinguish fixture execution from live upstream reads.
The label follows the configured upstream mode, not endpoint-host detection. No new setting
or index migration is required. The acceptance suite now checks the declared mode exactly.

## Security

No security fixes in this release.
