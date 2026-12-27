# One request for each identifier in a stateful session

## Changes for users

In a stateful HTTP session, a request whose JSON-RPC id belongs to a request that is still running is
refused with HTTP 400 and the JSON-RPC error -32600. A session belongs to one user, client and tenant: a token of another tenant gets HTTP 404.

## Upgrade

MCP already requires a new id for each request of a session. A client that repeats a request after
it lost the connection must use a new id. Stateless mode is unchanged.

## Security

A session belongs to the tenant of its verified token. No advisory or CVE identifier
exists.
