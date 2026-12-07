# Crafted scenarios have direct mutation-sensitive assertions

## Changes for users

The acceptance self-tests generate crafted documents during their owning test calls instead
of collecting them for unrelated tests. Exact error-detail and closure-counter input contracts
now fail assertions before server execution when a scenario key or field is wrong. Mutation
timeouts and infrastructure errors retain their existing classifications and caps.

The release-read diagnostic test also covers overlapping credential values, protecting full
redaction when one credential is a prefix of another.

## Upgrade

No action required. Server behavior and generated fixture content are unchanged.

## Security

No new security policy. The existing credential-redaction behavior is unchanged.
