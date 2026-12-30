# Consistent handling of resource reads and supplied clients

## Changes for users

Resource reads now record arguments in the audit log the same way as tool calls.
The server keeps supplied EVS, caDSR, Shared SI and index clients even when they
evaluate to false.

## Upgrade

If you set an EVS licence key, use HTTPS for both EVS REST and FHIR. If you set a
caDSR credential, use HTTPS for the caDSR REST API. Local HTTP endpoints on
`127.0.0.1`, `[::1]` and `localhost` need no change.

## Security

The server sends credentials only over HTTPS or over HTTP to the same machine.
