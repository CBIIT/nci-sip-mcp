# Consistent handling of resource reads, credentials and supplied clients

## Changes for users

The server no longer starts if an EVS licence key or a caDSR credential is set together
with a plain-HTTP base URL for a host other than this machine, for example a container
name in a compose network; see Upgrade. On protected servers, audit records of resource
reads now show fingerprints (SHA-256 hashes) of the argument names and values instead of
plain identifiers such as concept codes and releases, as tool calls already do. A program
that embeds the server and supplies its own EVS, caDSR, Shared SI or index client now
keeps that client.

## Upgrade

If the server no longer starts with `invalid_request` naming a URL setting, change that
URL to HTTPS. With an EVS licence key, this applies to both EVS REST and FHIR; with a
caDSR credential, to the caDSR REST API. Plain HTTP to `127.0.0.1`, `[::1]` and
`localhost` needs no change.

Update log queries or reports that match plain identifiers in resource-read records on
protected servers.

## Security

The server sends credentials only over HTTPS or over HTTP to the same machine.
