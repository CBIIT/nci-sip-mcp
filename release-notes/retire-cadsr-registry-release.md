# caDSR tools use item versions and export dates

## Changes for users

caDSR versions individual objects and has no registry-wide release endpoint.
`resolve_registry_release` reads the dated export listing and continues to return
`published: false`, `generatedAt` and `sourceDistribution`. Live caDSR content
still carries its own citations and retrieval time.

## Upgrade

Stop sending `registryRelease` to MCP tools. Calls that include it return
`invalid_request`. Continue to pass `release` where a tool accepts an EVS release.

Remove `--registry-release` from CLI scripts. `get-data-element` reports `unrecognized arguments`
and exits with status 2 before any upstream call.

The acceptance harness no longer needs `NCI_SIP_ACCEPTANCE_REGISTRY_RELEASE`.

## Security

No security fixes in this release.
