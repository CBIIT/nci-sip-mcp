# MAP-02: complete staging response and offline replay, 7 December 2026

`A. fixed anonymous capture → B. saved HTTP bytes → C. offline MCP replay → D. attribution`

## A–B. Captures

The owner opened the NIH VPN window at 14:21 UTC. The fixed request submitted
`White`, `caucasian`, `other`, `Martian` as a JSON array of `name` objects, with
`matchType: Restricted`, `function: match` and `Content-Type: application/json`.
Each call used verified TLS, no proxy, credential, cookie or redirect, a 45-second
end-to-end limit, a 1 MiB body bound and no automatic retry. These are direct HTTP
diagnostics, **not live MCP runs**. No acceptance fixture was refreshed or re-pinned.

| Capture | UTC start | Exact POST path on `cadsrapi-stage.cancer.gov` | Status / complete body | Seconds |
|---|---|---|---|---|
| [Wrong address, first](../evidence/cadsr-vmmatch-2026-12-07/wrong-address-first/capture.json) | 14:22:12 | `/vmMatch/v1/vmMatch` | 404, HTML, 93 bytes | 0.618485 |
| [Wrong address, unchanged retry](../evidence/cadsr-vmmatch-2026-12-07/wrong-address-retry/capture.json) | 14:22:22 | `/vmMatch/v1/vmMatch` | 404, HTML, 93 bytes | 0.575857 |
| [Server form, separately authorized](../evidence/cadsr-vmmatch-2026-12-07/server-form/capture.json) | 14:27:54 | `/rad/vmMatch/v1/vmMatch` | 200, JSON, 39,594 bytes | 7.232058 |

At B, the metadata links each retained `request.json` and original `response.bin`.
The bodies are stored losslessly as `response.bin.gz` so text-formatting hooks cannot
change their line endings. Decompression yields the exact captured bytes, not a JSON
re-render; metadata and hashes describe those decompressed bytes.
The server-form body's SHA-256 is
`a26571a92a144f8b03a7a03cd42a55f27da3962487fe919ebf385c840414c079`.
Both wrong-address bodies have SHA-256
`e5ab227e14db78817f0753c11f87b1fe0e97548b4751035e88119884a468579d`.
The original and corrected capture scripts are retained in that evidence directory;
their hashes are in the metadata. They are historical evidence, not authorization
to run them again. The VPN window is closed; no further live calls are authorized.

## C. Offline replay

At B, the successful body reports `apiResponse.type: S` and these groups:

| Input | Upstream `numberOfMatches` | Upstream `matches` |
|---|---|---|
| White | `"9"` | 9 rows |
| caucasian | `"2"` | 2 rows |
| other | `"62"` | 62 rows |
| Martian | `"0"` | absent |

At C, `pdm run python tmp/688-offline-replay.py` at `01f51cc` supplied the saved HTTP
200 bytes to the real MCP server through the existing HTTP test seam. It returned
73 matches, `isError: false`, with one intercepted HTTP attempt and no live requests.
The wrong-address 404 replay returned `upstream_unavailable`, status 404 and the next
step: “Check the configured base URL and credentials for this upstream.” It did not
return an empty success. The retained regression is
`tests/test_cadsr_protocol.py::CaDSRProtocolTest::test_captured_successful_vm_match_preserves_matches_beside_an_omitted_zero_group`.

## D. Attribution and limits

At D, the 404s are **capture-address errors**: the first script omitted `/rad`, which
the staging base in `QUICKSTART.md` includes. They are not caDSR defect evidence.
The corrected POST uses the server's `VM_MATCH` path (`src/nci_sip_mcp/cadsr.py`) after
the staging base's `/rad` prefix. It does not reproduce an unreadable response.

Commit `807870f68ff39bfa707ddf0d6a05addef80f6ffb`, already merged on 3 December,
accepts a missing matches list only when the count is exactly the string `"0"`
and the upstream envelope explicitly reports success. The captured Martian group
has that shape. Malformed or positive-count omissions remain explicit errors.

**Inference:** the older parser's refusal of that valid omission could explain the
25 November / 2 December collaborator errors. Confirming that historical attribution
requires those runs' exact server revisions and raw response bodies, which were not
retained. This capture proves the current result, not their cause or deployment identity.
Matching quality and latency were not evaluated.

MAP-07/CDE Match was not called here. The separately assigned credentialed staging
investigator owns that capture; its attribution remains outside this MAP-02 evidence.
Issue [#688](https://github.com/CBIIT/nci-sip-mcp/issues/688) stays open until both are resolved.
