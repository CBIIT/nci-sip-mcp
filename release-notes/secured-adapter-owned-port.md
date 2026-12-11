# Secured fixture adapters retain their listening port

## Changes for users

Secured acceptance fixtures now let their child adapter choose and retain an available
loopback port, avoiding a reservation gap between the harness and adapter.

## Upgrade

Custom secured adapters must use `NCI_SIP_TEST_HTTP_ENDPOINT_FILE` instead of
`NCI_SIP_TEST_HTTP_PORT`. Bind loopback port 0, derive the authentication audience from
the retained socket, and atomically publish only its decimal port in a mode-0600 file
at the supplied path before serving. See the acceptance README's secured caller fixtures.

## Security

No security fixes in this release.
