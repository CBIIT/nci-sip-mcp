# Bounded requests, complete answers and a prompt health check

## Changes for users

Tool arguments have limits that are far above any known use: 1,000 entries in one list or
object, 256 characters for codes, ids, releases, versions and terminologies, and 1,000
characters for the text of one caDSR match header. The input schemas state them, and a longer
argument is invalid_request before any upstream work. One HTTP request may have 10,000 entries in
all, and a larger one gets HTTP 413. A request that opens a stateful HTTP
session may have 65,536 bytes and 256 entries; a larger one gets HTTP 413. Codes that are repeated in
get_concepts count against the answer size, once for each time they are returned.

An answer that a platform leaves unfinished is an error instead of a short or empty result: HTTP
202 or 206 (a GET is sent once more first,
after the wait that Retry-After asks for), or caDSR matches that are announced without any row. If
caDSR announces another number of matches than it sends, match_data_elements, match_value_meanings and
harmonize_data_dictionary return the matches with a warning that names both numbers. The audit record of a call now holds this
warning, and also the warning that get_release_alignment already returned. The call deadline now also covers
the time in which a platform sends its response, and an index search that ends after the deadline
is an error. Searches of the local index run one after another.

An answer that the call deadline or the request budget cut, a semantic or hybrid search, and the
manifest of the active index have ttlMs 0, so clients do not keep them. The server no longer offers change subscriptions, because it never
publishes a change. An unknown prompt or a
missing prompt argument is answered with the JSON-RPC error -32602; with a caller policy, an
unknown prompt is permission_denied. An
embedding model that is given by a path is shown by its name only, except a relative path of two
parts, which looks like a published name.

The health check stays prompt while many large answers are built. A container that cannot start
names the setting to correct, also for the sign-in integration, a port in use and a host that is
not on the machine. A port in use ends the server with exit code 1 instead of 3. Each call of
`nci-sip-mcp serve` has its own correlation identifier.

Nodes of a hierarchy or neighbourhood carry the leaf flag wherever EVS gives it, whatever the page
size.

## Upgrade

No configuration change. A client that sends longer identifiers or lists must shorten them. A
client that subscribed to changes should read the resource again when it needs current content. A
monitor that looks for the text of a missing sign-in integration in the container log should look
for the event container_startup_failed and the parameter NCI_SIP_HTTP_AUTH_FACTORY.

## Security

Small requests can no longer cause much larger memory, log or processing work, and an error of an
installed permission resolver no longer reaches the caller. No advisory or CVE identifier exists.
