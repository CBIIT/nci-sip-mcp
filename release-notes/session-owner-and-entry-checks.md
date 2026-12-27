# Checks of the session owner and of long lists in every entry point

## Changes for users

The command line refuses more than 1,000 entries in one list as invalid_request before any upstream
work, as MCP calls already do. In a stateful HTTP session, a request with the reserved id _GET_stream
gets HTTP 404 from a token that does not own the session, like every other request.

A verified token whose tenant is not text is refused with HTTP 401. A token without a tenant is
accepted as before.

## Upgrade

A sign-in integration that sets the tenant as a number or another type must set it as text. An
application that calls create_http_app with stateful sessions and an authority_resolver must also
give a token verifier; without one it no longer starts. Installed sign-in integrations always have one.

## Security

Two different tenants can no longer count as the same owner of a session. No advisory or CVE
identifier exists.
