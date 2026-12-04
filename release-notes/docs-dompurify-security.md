# Update the documentation DOMPurify dependency

## Changes for users

The documentation asset lock updates DOMPurify from 3.4.17 to 3.5.0. Mermaid remains 12.3.0;
no server tool inputs or outputs change. The documentation runtime is rebuilt from the lock.

## Upgrade

For local documentation, rerun the documented `npm ci` and asset-build sequence. The hosted
documentation and companion assets are rebuilt by CI.

## Security

DOMPurify 3.4.17 is replaced by 3.5.0 to address high-severity
[GHSA-hrxw-jjj6-2g2j](https://github.com/advisories/GHSA-hrxw-jjj6-2g2j) and medium-severity
[GHSA-qm7q-q8h9-jg8q](https://github.com/advisories/GHSA-qm7q-q8h9-jg8q). Exposure of the
documentation site through Mermaid's use of DOMPurify, including the affected
`SAFE_FOR_TEMPLATES` path, was not established. This is a dependency remediation, not an
assessment that the site was exploitable.
