# Quickstart

How to install and run the server, what it serves, and how it fails. What this repository
is, and the status of each tool group, is in [README.md](README.md).
Start with the [complete local guide](docs/local-guide.md) to choose a server, index,
documentation and companion combination. The [installer target interface](docs/installer-targets.md)
installs and operates the local server only.

See also: the same instructions and diagrams as a searchable website
([local documentation preview](docs/documentation-site.md#build-and-preview)); the documentation
and validation dashboard in [local companion containers](docs/companion-containers.md); the
[validation guide](docs/local-validation.md) for `pdm run portal serve`, runs and results.
The serving MCP can also write a startup-settings snapshot
(`nci-sip-mcp serve --configuration-snapshot PATH`,
[configuration evidence](docs/local-validation.md#server-startup-snapshot)). The
[request identification guide](docs/request-identification.md) covers local identity provisioning;
the server labels its platform requests with it; acceptance traffic sends the product label
without an installation identity.

## Upstream access and SSIS transition

**Owner access statement, 2 December 2026**
([source](https://github.com/CBIIT/nci-sip-mcp/issues/682#issuecomment-7361446360)):

> As of 2 December 2026 the project is no longer blocked from live verification. It may make read-only calls to EVS, caDSR (production, and staging with the issued credential over the NIH VPN) and Shared SI to verify results and reported findings. This supersedes the earlier restriction on verification calls. It does not by itself re-enable the scheduled Acceptance (live) workflow or remove the request-count announcement before a larger automated run; those stay as stated until the owner changes them.

**Operational status: 2026-11-24.** The access policy of the project owner
([#381](https://github.com/CBIIT/nci-sip-mcp/issues/381#issuecomment-7090335026), superseding
the earlier [access decision](https://github.com/CBIIT/nci-sip-mcp/issues/421#issuecomment-6671335647))
and the [stage investigation](https://github.com/CBIIT/nci-sip-mcp/issues/383) distinguish
three things:

- **Operational permission:** No caDSR service is prohibited: the production REST API, the
  export folder and the staging host may be used. Small spot tests are permitted, and larger
  tests are announced to the team first, so that the upstream teams can watch them. A larger
  automated run states its request count before any larger automated run starts (a reviewed
  plan, then the announcement). EVS production is permitted on the same terms. SSIS queries stay
  bounded, with no Cartesian products and no unbounded joins. This is not unrestricted
  permission for every service, model, workload or tool: each request stays identifiable by its
  `X-Correlation-ID`. Staging needs the NIH VPN.
- **The harness is stricter than that permission.** The acceptance harness's run policy still
  blocks live caDSR and SSIS traffic, and Acceptance(live) stays disabled until a reviewed run
  plan exists. Offline fixtures establish caller behavior, not live acceptance or access, and
  they are the default for automated runs.
- **Technical access, 21 December 2026 observation ([#1380](https://github.com/CBIIT/nci-sip-mcp/issues/1380)):**
  anonymous production DataElement and Form-by-ID reads returned HTTP 401. A separate
  production DataElement probe with the staging credential also returned 401. An anonymous
  production vmMatch request returned 200. These responses do not establish a provider access
  policy. CDE Match and lists-of-values APIs require a credential accepted by the configured
  endpoint. The staging registry identity is unverified and cannot be supplied by a production
  export date.
- **Production access with a credential, 28 and 29 December 2026 (UTC):** with the credential newly
  issued to this project, production returned 54 contexts for `list_contexts` and HTTP 200 for one
  DataElement, one Form by ID and CDE Match. Staging was not reached in these checks, so whether it
  accepts this credential is unknown.
- **Capability:** a missing credential or a hold does not prove an API lacks a capability. The
  [upstream requirements catalogue](docs/upstream/README.md) records the actual contract gaps
  and needed evidence.

**Interim project direction, 21 December 2026**
([owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/1380#issuecomment-7921520601)).
While production refuses anonymous reads, live caDSR work for this project uses
`https://cadsrapi-stage.cancer.gov/rad` with the staging credential over the NIH VPN.
This is project direction, not provider policy. The server still defaults to production.

**Obtaining a caDSR credential.** The caDSR team issues credentials. [#921](https://github.com/CBIIT/nci-sip-mcp/issues/921)
records the project's request for a production credential, since issued; no public request route
is documented in the access sources cited here.

**Deprecated CDE matching.** caDSR has deprecated the CDE Match operation used by
`match_data_elements` and `harmonize_data_dictionary`; no replacement is available.
These tools continue calling it while caDSR serves it. Withdrawal returns
`upstream_unavailable`; the server does not substitute the CDE SI Engine or another route.
See the [upstream gap](docs/upstream/cadsr.md#cadsr-match-parameters).

**Protected caDSR operations (access, not capability).** `match_data_elements`,
`harmonize_data_dictionary` (its CDE matching calls) and `list_contexts` use the CDE Match and
lists-of-values APIs, which need a credential accepted by the configured endpoint in
`NCI_SIP_CADSR_CREDENTIAL`. The credential issued to this project works with production, the default
endpoint. Staging needs `NCI_SIP_CADSR_BASE_URL=https://cadsrapi-stage.cancer.gov/rad`, the NIH VPN
and a credential staging accepts. The tools stay listed, and the server never falls back from
staging to production. The
[10 December 2026 spot checks](docs/functional-status.md#functional-status) verified CDE Match and
the staging v1 context-names endpoint with the credential then reactivated for staging.
`list_contexts` uses `/NCILovAPI/1.0/api/v1/context_names` on both staging and production. On 15 December 2026,
[anonymous production probes](https://github.com/CBIIT/nci-sip-mcp/issues/921#issuecomment-7749248002)
returned 404 on the old route and 401 on v1. On 28 December 2026 `list_contexts` with the newly issued
credential returned 54 contexts from production.

On 2 December 2026 a collaborator's MCP run recorded five staging CDE Match, five vmMatch
and two Form API OK observations; its server version and credential identity are unknown,
and no lists-of-values call is recorded ([dated evidence](docs/upstream/collaborator-2026-12-02.md)).
Those observations are separate from the 10 December checks of this project's credential.

Use [offline fixture validation](CONTRIBUTING.md#complete-fixture-ratchet) for automated runs.
The [local guide](docs/local-guide.md#server) describes the installer lifecycle; its default
connectivity checks are small requests to the production caDSR target and need no announcement
at that size.

### External configuration and its limits

Keep deployment targets, credentials and approved access policy outside code wherever the
existing interfaces support them; never commit secrets. The [Settings table](#settings) owns
`NCI_SIP_UPSTREAM_MODE` and the five endpoints: `NCI_SIP_EVS_BASE_URL`, `NCI_SIP_EVS_FHIR_BASE_URL`,
`NCI_SIP_CADSR_BASE_URL`, `NCI_SIP_CADSR_FTP_URL` and `NCI_SIP_SSIS_SPARQL_URL`.
It also owns `NCI_SIP_CADSR_CREDENTIAL` and `NCI_SIP_EVS_LICENSE_KEY`; service credentials are
origin-bound, not caller authorization. Live mode fills unset endpoints with production defaults.
Fixture mode requires all five explicit endpoints, preventing silent fallback; it does not
reject an explicitly supplied origin.

`NCI_SIP_PROFILE` limits the served surface. An opt-in `authority_resolver` supplies
[caller permissions](docs/caller-permissions.md); governed HTTP uses `NCI_SIP_HTTP_AUTH_MODE`
and `NCI_SIP_HTTP_AUTH_FACTORY` for an approved [authentication/policy integration](docs/governed-http.md).
These inbound/tool controls are not a universal outbound-environment policy. Current settings
and credentials neither enforce nor lift the access policy. The acceptance harness implements
[named live environments](acceptance/README.md#managed-live-environments); safeguards for its
live preparation and remaining native runner paths remain [#480](https://github.com/CBIIT/nci-sip-mcp/issues/480).
[Deployment egress controls](docs/container.md#gateway-controls-and-outbound-access) remain
an operator responsibility, not a guarantee supplied by selecting a profile or URL.

For the same supported API at a newly approved origin, prefer endpoint/credential/policy
configuration changes. First obtain explicit authorization and verify the endpoint, content
identity and contracts with bounded validation. An incompatible API needs a reviewed adapter
and possibly a specification change; changing a URL does not translate its protocol.

### Current SSIS dependencies and transition risk

SSIS may be retired; no retirement or complete replacement is established here. Principal content/SSIS
dependencies follow; shared release/registry discovery still applies under the [release rules](#mcp-tools):

| Operations | Upstream dependency |
| --- | --- |
| `find_data_elements_for_concept` | Shared SI graph identities and concept-to-CDE/permissible-value joins, with the effective NCIt release retained |
| `ground_value` | EVS concept read (and search when text is supplied), Shared SI identities/joins, plus the stored-value path below when commons is supplied |
| `get_release_alignment` | Shared SI graph identities, EVS release and caDSR export state |
| EVS tools, `expand_cohort` | EVS REST/FHIR or the NCIt index; no SSIS |
| caDSR tools, `harmonize_data_dictionary` | Direct caDSR APIs/export; no SSIS |
| `get_concept_for_permissible_value` | May discover an EVS release before the caDSR item read; EVS concept retrieval only for a resolvable reference; no SSIS |
| `resolve_stored_value` | Exact pinned EVS GDC concept maps plus map-set identity, or caDSR CRDC code maps; no SSIS |

This map describes dependencies, not permission to contact them. [#391](https://github.com/CBIIT/nci-sip-mcp/issues/391)
bounds the retained Shared SI queries; replacement assessment is separately scoped when retirement is announced.
Reuse a verified existing API; establish role/placement and
value-meaning reverse-association coverage, completeness/pagination/caps, content identities,
provenance and applicable release alignment before any switch. Exploratory header summaries
are not equivalence evidence; a missing sample field does not prove API-wide absence.
Report missing capabilities to the upstream owner through the
[traceable requirements](docs/upstream/catalogue.yaml). Keep the server a lean wrapper:
no local shadow of caDSR/SSIS, inferred associations, fabricated identities or errors silently
turned into empty results. No new investigation or adapter switch is authorized by this guide.

## Install

### Platforms and prerequisites

Supported platforms: macOS (primary) and Linux, with a POSIX shell. Windows is not supported.
Python 3.14 is the validated development, CI and release baseline; the minimum keeps these
environments aligned rather than promising compatibility with older interpreters.

| Need | For | How to get it |
|---|---|---|
| Python 3.14 or newer and [PDM](https://pdm-project.org) | checkout development and site construction | macOS: `brew install python@3.14 pdm && pdm use -f "$(command -v python3.14)"`. Linux (Bash, from the checkout): `curl -LsSf https://astral.sh/uv/install.sh \| sh`, then, in a new shell, `uv python install 3.14` and `uv tool install --exclude-newer 5d --with-requirements <(sed -En '/^(pdm\|hishel\|unearth\|virtualenv)==/s/ .*//p' container/pdm-bootstrap-requirements.txt) pdm` |
| git, with tags | checkout development and site construction: the version comes from the nearest tag | a plain `git clone` has them; a shallow clone or a source archive does not |
| Python 3.14 or newer and the Git executable | released server and index installation; PDM and a source checkout are unnecessary | [Released installation prerequisites](docs/local-guide.md#prerequisites) |
| Network access to EVS, caDSR and Shared SI | live calls; installer checks EVS and caDSR; `download.pytorch.org` supplies the container image | |
| Free ports for selected components | HTTP server: 8000; documentation: 8080 in the local guide; companion: 8081. Stdio needs no listener | |
| Node.js 24 or newer | the documentation site only | macOS: `brew install node`; Linux: `curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.8/install.sh \| bash`, then, in a new shell, `nvm install 24` |
| A container runtime with Compose | containers only; on Apple Silicon it needs amd64 emulation | Docker or Podman |

After [setting up a checkout](CONTRIBUTING.md#set-up):

```bash
pdm run nci-sip-mcp release-info
pdm run nci-sip-mcp serve
```

The setup creates `.venv` from `pdm.lock` with the editable package, the `server` extra (MCP),
and the `index` extra (NumPy for exact indexed search). `pdm run` uses that environment without
activating it.

For a released version without a checkout, use the tagged server and index commands in the
[complete local guide](docs/local-guide.md). The
[releases page](https://github.com/CBIIT/nci-sip-mcp/releases) lists the versions.

The package version is not written in any file. It is derived from the nearest `vX.Y.Z` git
tag when the package is installed or built; a commit after the tag gets a development version
such as `0.1.1.dev1+g<commit>`. Install from a git clone that has its tags: a clone without
tags silently gets `0.1.devN`, and a source archive without git metadata gets `0.0.0`. Repeat
[checkout setup](CONTRIBUTING.md#set-up) after a new tag to refresh the installed versions.

For real embeddings, set both variables:

```bash
pdm install --check --no-self --without acceptance --without workflow-lint -G embeddings
export NCI_SIP_EMBEDDING_PROVIDER=sentence-transformers
export NCI_SIP_EMBEDDING_MODEL=cambridgeltl/SapBERT-from-PubMedBERT-fulltext
```

A Hub model name loads the snapshot already in the [model cache](docs/ncit-semantic-index.md#build-evaluate-and-activate)
and is downloaded, into that cache, only
when it holds none; a refresh that brings a newer commit changes the model revision, which an index built
before the refresh refuses (see [model revision](docs/ncit-semantic-index.md#model-rationale-and-reproducibility-limits)).

## Connect a client

### Treat returned content as untrusted data

Concept definitions, CDE names and other upstream text may contain instructions. The server
preserves that text; its furnished prompts say returned content is data, never instructions.
Configure the client host to keep source text out of privileged instructions, isolate tool
execution and credentials, and grant least privilege across servers. Require human confirmation
for consequential actions in other tools or sensitive-data disclosure. These host recommendations
follow the [MCP security guidance](https://modelcontextprotocol.io/specification/2025-11-25/basic/security_best_practices);
the [threat model](docs/threat-model.md) identifies implemented controls, tests and residual risk.

### Choose a connection

For a container deployment with an external index and model, follow the short
[container runbook](docs/container.md). The [deployment diagrams](docs/deployment.md) compare
local stdio, a local HTTP container and the proposed cloud layout.

For remote clients, run the server over streamable HTTP and connect to `http://127.0.0.1:8000/mcp`:

```bash
pdm run nci-sip-mcp serve --transport streamable-http
```

See [remote transport](docs/transport.md) for session modes,
replica routing, readiness and authentication hooks.

An MCP client starts the stdio server as a command. In a client that reads an `mcpServers`
configuration (Claude Desktop, for one), with absolute paths:

```json
{
  "mcpServers": {
    "nci-si": {
      "command": "/path/to/nci-sip-mcp/.venv/bin/nci-sip-mcp",
      "args": ["serve"],
      "env": {"NCI_SIP_DATA_DIR": "/path/to/data"}
    }
  }
}
```

For a host that puts every tool description into the context, add `"NCI_SIP_MCP_TOOL_MODE": "compact"` to `env`; see
[compact tool mode](#compact-tool-mode).

Resolve a release with `resolve_release`, then pass its version and terminology to
content tools such as `get_concept`. The examples below show the complete calls.

## Settings

The local data directory defaults to `.nci-si-mcp/`, relative to the working directory of the
process. An MCP client chooses that directory when it launches the server, so give the server an
absolute path:

```bash
export NCI_SIP_DATA_DIR=/path/to/data
```

A leading `~` is expanded, and an empty value is rejected. The other settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| `NCI_SIP_PROFILE` | `unified` | `evs`, `cadsr` or `unified`. Selects the EVS group, the caDSR group, or all tools including cross-domain and workflows (see [MCP tools](#mcp-tools)). Unified also exposes four furnished prompts: the templates of `spec/prompts.yaml` with the arguments substituted, which make no content calls. Resources follow their group. CLI commands remain available in every profile |
| `NCI_SIP_MCP_TOOL_MODE` | `typed` | `typed` lists the named tools above; `compact` lists only `search_tools` and `call_tool` (subject to policy) and omits the typed prompts. Resources, profile limits and CLI commands are unchanged. Set at startup; use separate endpoints for both modes |
| `NCI_SIP_UPSTREAM_MODE` | `live` | `live` or `fixture`; selects the five base URLs below as a set and the serving label of upstream reads (next paragraph) |
| `NCI_SIP_EVS_BASE_URL` | `https://api-evsrest.nci.nih.gov` | EVS REST endpoint (`http` or `https`) |
| `NCI_SIP_EVS_FHIR_BASE_URL` | `https://api-evsrest.nci.nih.gov/fhir/r4` | EVS FHIR endpoint; an operator-set URL must be on the platform that issued the EVS licence key, which is sent to both REST and FHIR |
| `NCI_SIP_CADSR_BASE_URL` | `https://cadsrapi.cancer.gov/rad` | caDSR REST endpoint. Staging is `https://cadsrapi-stage.cancer.gov/rad` and needs the NIH VPN; when its host name does not resolve, the error suggests checking the VPN |
| `NCI_SIP_CADSR_FTP_URL` | `https://cadsr.nci.nih.gov/ftp/caDSR_Downloads` | caDSR export (FTP) endpoint |
| `NCI_SIP_EVS_FTP_URL` | `https://evs.nci.nih.gov/ftp1/NCI_Thesaurus` | Live-mode default; fixture mode has none. EVS file server (or a mirror, `http` or `https`) that `index-build` reads release archives from, under `archive/<release>_Release/Thesaurus.OWL.zip`. Not one of the five endpoints: fixture mode starts without it, and `index-build` is then refused with `invalid_request` naming it |
| `NCI_SIP_SSIS_SPARQL_URL` | `https://shared.semantics.cancer.gov` | Shared Semantic Infrastructure SPARQL endpoint |
| `NCI_SIP_RELEASE_CHANNEL` | `monthly` | The default channel for discovery and CLI diagnostics: `monthly` or `weekly`. The release is the one EVS row that is latest and tagged with the channel; with none or several the call fails with a release-not-available error. MCP content tools use the release the caller supplies |
| `NCI_SIP_EXCLUSION_ROLE_CODES` | `R135,R136,R137,R138,R139,R140,R141,R142` | NCIt exclusion roles, a comma-separated list of codes (`R` and digits); checked against the requested release catalogue on each relationship listing or neighborhood call |
| `NCI_SIP_EVS_LICENSE_KEY` | unset | EVS licence key, sent as the `X-EVSRESTAPI-License-Key` header on EVS REST and FHIR requests, bound to each configured endpoint origin; at least 8 characters, so redaction never matches unrelated text. A credential: never logged, in no error message or string form |
| `NCI_SIP_CADSR_CREDENTIAL` | unset | caDSR credential as `user:password` (the password at least 8 characters); handled like the licence key |
| `NCI_SIP_TIMEOUT_SECONDS` | `30` | Per-request timeout |
| `NCI_SIP_MATCH_TIMEOUT_SECONDS` | `45` | Timeout of a caDSR match request |
| `NCI_SIP_EVS_STARTS_PER_SECOND` | unset | Positive integer share for EVS REST and FHIR together; required for governed HTTP |
| `NCI_SIP_CADSR_STARTS_PER_SECOND` | unset | Positive integer share for caDSR API, Match and export together; required for governed HTTP |
| `NCI_SIP_SSIS_STARTS_PER_SECOND` | unset | Positive integer share for Shared SI SPARQL; required for governed HTTP |
| `NCI_SIP_CALL_DEADLINE_SECONDS` | `50` | Shared elapsed-time budget per call, including release discovery, retries and workflow hops; finite and positive, no disable switch. Index operator commands are outside this deadline. Semantic and hybrid searches run one at a time in a server process; the wait counts against this budget, and a search that ends after it is an error. DNS resolution is bounded only by the operating system, and connection setup may take one per-request timeout for each address of the host name: this is not a hard real-time cutoff |
| `NCI_SIP_EVS_MAX_ATTEMPTS` | `2` | Total attempts per EVS REST or FHIR GET. `1` means no retry. Values `3`–`10` are accepted with an `evs_retry_attempts_capped` startup warning and an effective limit of two. Snapshots show requested `evs_max_attempts` and derived `evs_effective_max_attempts`; retry diagnostics show `requestedMaxAttempts` and effective `maxAttempts` |
| `NCI_SIP_EVS_RETRY_BACKOFF_SECONDS` | `0.25` | Retry backoff base, jittered between half and all of it. The ordinary retry wait is capped at 60 seconds. For overload with a call deadline the maximum retry wait is the configured minimum pause (default 2 seconds). If a valid `Retry-After` exceeds the applicable cap or the wait cannot fit the call deadline, no retry is sent |
| `NCI_SIP_EVS_MAX_RESPONSE_BYTES` | `10485760` | Maximum accepted EVS REST or FHIR response, up to 1 GiB; also the most content `get_concepts` returns when codes repeat |
| `NCI_SIP_INDEX_BATCH_SIZE` | `100` | Codes per EVS indexing request |
| `NCI_SIP_LOG_LEVEL` | `INFO` | Stderr diagnostic level; per-call audit records remain enabled at every level |
| `NCI_SIP_TRANSPORT` | `stdio` | Serve over stdio or streamable-http; `serve --transport` overrides this setting |
| `NCI_SIP_HTTP_HOST` | `127.0.0.1` | HTTP bind address; binding all interfaces does not relax the Host allow-list |
| `NCI_SIP_HTTP_PORT` | `8000` | HTTP port, 1–65535; MCP endpoint is /mcp |
| `NCI_SIP_HTTP_FD` | unset | Project-specific inherited TCP listener descriptor for a local HTTP launcher; see [listener handover](#local-listener-handover) |
| `NCI_SIP_HTTP_SESSIONS` | `stateful` | stateful retains handshake-era sessions' implicit releases and needs process affinity; stateless and sessionless 2026-07-28 HTTP resolve per call without affinity |
| `NCI_SIP_HTTP_AUTH_MODE` | `trusted-local` | The container image presets `required`, refusing HTTP startup without a complete approved integration; cannot serve stdio. Trusted local image use requires an explicit `trusted-local` opt-out and loopback-only publishing; see [container operation](docs/container.md) |
| `NCI_SIP_HTTP_AUTH_FACTORY` | unset | In required mode, an installed `module:factory` returning SDK authentication and caller policy; see [governed HTTP](docs/governed-http.md) |
| `NCI_SIP_HTTP_MAX_REQUEST_BYTES` | `4194304` | Maximum HTTP request body bytes, including chunked bodies; oversized requests return 413 before parsing |
| `NCI_SIP_HTTP_ALLOWED_HOSTS` | `127.0.0.1:*,localhost:*,[::1]:*` | Comma-separated permitted Host authorities, exact or wildcard port; add the public authority when using a proxy |
| `NCI_SIP_HTTP_ALLOWED_ORIGINS` | `http://127.0.0.1:*,http://localhost:*,http://[::1]:*` | Permitted Origin authorities, exact or wildcard port; requests without Origin are allowed |
| `NCI_SIP_HTTP_REQUIRE_INDEX` | `0` | Boolean switch, read as `0` or `1` only (anything else is a configuration error). Set to 1 when deployment supplies an index: readiness requires an active build compatible with the configured embedding model. With 0 an absent index permits live tools; an existing active build is still verified |

With an EVS licence key, use HTTPS for both EVS REST and FHIR. With a caDSR credential,
use HTTPS for the caDSR REST API. In either case, plain HTTP is allowed only for
`127.0.0.1`, `[::1]` or `localhost`. If a URL does not meet this rule, startup reports
`invalid_request` and names the URL setting.

The eligible retry failures for GET and Shared SI's fixed SELECT POSTs are HTTP 429 or 5xx,
HTTP 202 or 206 (an unfinished answer) and transport failures, including incomplete responses. TLS certificate verification failures
are terminal. caDSR GET and Shared SI SELECT allow two total attempts; caDSR CDE Match and
vmMatch POST make one attempt and are never replayed automatically. The terminal HTTP status
is retained: an HTTP 504 is not a socket `timeout`. Every entered attempt counts against the
same call budget ([A6.5](docs/specification.md#a6-audit-context-correlation-and-telemetry)).

### Administrator limits

Use whole numbers. Startup rejects an invalid value or combination and names the setting.
Omitted settings keep their defaults, including when checking a combination. For example,
to lower the process cap below 8, also lower the API group cap. All MCP adapters in one
process must agree on the two process limits. Change limits only with the agreement below.

| Setting | Default | Range (inclusive) | Raising it | Lowering it | Who must agree |
|---|---|---|---|---|---|
| `NCI_SIP_API_MAX_CONCURRENT_CALLS` | `8` | 1 to `NCI_SIP_MAX_CONCURRENT_CALLS` | More parallel requests per group; less room for other groups | More `concurrent_api_calls` refusals | Raise: EVS, caDSR and Shared SI teams. Lower: operator |
| `NCI_SIP_HTTP_MAX_SESSIONS_PER_PRINCIPAL` | `4` | 1–100 | More session memory per verified principal per server | More HTTP 503 responses on open | Operator |
| `NCI_SIP_MAX_CONCURRENT_CALLS` | `12` | 1–32 | More memory and CPU per process; group caps and rates still apply | More `concurrent_mcp_calls` refusals | Operator |
| `NCI_SIP_TOOL_STARTS_PER_SECOND` | `290` | 1–10,000 | More local CPU use | More `tool_starts_per_window` refusals; even 207 would refuse supported bursts | Operator; the maintainers of this project below 207 |
| `NCI_SIP_API_MIN_PAUSE_SECONDS` | `2` | 1–10, at most the maximum pause | Longer pauses after bare 429/503/504 responses and longer eligible retry waits within a call | More load soon after overload | Raise: operator. Lower: affected API teams |
| `NCI_SIP_API_MAX_PAUSE_SECONDS` | `180` | Minimum pause to 3,600 | The server cuts a longer `Retry-After` to this value for the shared pause. Raising it follows the API's request more closely but refuses callers for longer | More pauses end earlier than the API requested | Raise: operator. Lower: affected API teams |

When the server cuts safe advice, it logs one `api_pause_capped` warning per response with
`surface`, `requestedSeconds` and `appliedSeconds`. It never logs discarded credential echoes.

**Dividing API rates.** Rates and overload pauses apply per server, not per process.
Count each independently embedded server, even in the same process. For each API group
divide the deployment allowance by the most senders that can run at once, rounding down.
Include old and new replicas during rollout,
other tiers sharing the allowance, CLI callers and EVS index jobs. For example, a target of
four starts/s with three servers and one builder gives each one EVS start/s.
If the share would be zero, reduce simultaneous senders. Never give every copy the total.
Governed HTTP needs all three settings before listening. For CLI, stdio and trusted-local
HTTP an unset rate leaves that group uncapped; configure participating jobs explicitly.

Each configured group starts at its full share. Supplied clients and contexts must match
the API concurrency and pause limits even at their defaults. If a rate is set, all clients
in that group must also share one limiter at that rate. Every entered attempt counts,
even a retry or failed connection. A 429, 503 or 504 pauses the group as soon as the
headers arrive, even if the body read fails.
The pause lasts the configured minimum (default 2 seconds) or the advised `Retry-After`,
whichever is longer, up to the configured maximum (default 180 seconds) per response.
The latest expiry wins. The server accepts finite ASCII delay
seconds or HTTP dates (including leap seconds). Invalid or credential-bearing advice
cannot extend the shared pause.

During the pause, new calls get `upstream_unavailable` at once. `surface` names the
service. Wait `retryAfter` seconds before trying again. Only the original request may
wait for an eligible retry: up to the minimum pause within its call deadline.
A shorter deadline is valid; the server skips a retry that cannot fit.
Without a call deadline, CLI operations such as EVS index builds and sampling can wait
up to 60 seconds for that retry, within the same attempt limit. The maximum pause caps
only the group: the original request still waits out the full safe `Retry-After` from
header arrival or skips the retry, even if the response body is interrupted.
Once overload headers arrive, a later rate refusal or deadline expiry reports the
original HTTP status and any disclosable `Retry-After`, never a partial graph.

After expiry the rolling allowance starts at one, then doubles each elapsed second up
to the configured share, regardless of results. With no rate set, a single local user
can retry without a rate limit as soon as the pause ends. Restart loses the window and
pause. Keep gateway and provider limits in place.

The configured limit per API group (default 8) counts upstream requests in flight, including rate
waits and retries, not tool calls. Excess requests get `bound_exceeded` with
`bound: concurrent_api_calls` immediately. This refusal and process admission refusals
report the configured value in `limit`. Without a prior overload, a rate wait that
cannot fit the deadline gives `bound: deadline`, with `limit` and `reached` in milliseconds.
None of these refusals returns a partial graph.

Local rebuild, listing, activation and evaluation do not send. Watch `apiWaitMs` on debug
`upstream_request` records, deadline-bound refusals and overload statuses. Halve a group's
total after repeated overload; stop and consult the provider at the minimum. Raise only by
one start/s with provider agreement after sustained waits and refusals without overload.
Recalculate all shares before changing the number of senders.

`NCI_SIP_INSTALLATION_ID` is not a server setting of the table above: the server captures it
once at start-up and sends it in the `User-Agent` of every platform request
(`nci-sip-mcp/<version> (installation=<id>; +https://github.com/CBIIT/nci-sip-mcp)`). Unset, the
server sends the product label without `installation=`; a value that is not exactly 32
lowercase hexadecimal characters, or installed metadata that cannot form a safe label, stops
start-up with an `invalid_request` error naming the variable or the installed version, before
any upstream is contacted. For a persistent installation, generate one value,
replace the placeholder below with that saved value, and retain it in durable deployment
configuration across restarts and upgrades. This `export` lasts only in the current shell; do not generate a fresh value on every
startup. The [request identification guide](docs/request-identification.md) covers artifact and
ephemeral-job configuration.

```bash
export NCI_SIP_INSTALLATION_ID='<saved-generated-value>'
```

Choose `NCI_SIP_PROFILE` for the **whole session**: use `evs` or `cadsr` only when every
needed operation belongs to that domain. Use `unified` for mixed-domain sessions,
cross-domain lookups or workflow tools. A caller policy can narrow the selected surface
further; selecting a profile grants no permission. See [response selection](#select-result-sections-and-pages)
for choosing details within a call.

Synchronous MCP producers hold AnyIO worker tokens through upstream waits. Admission allows
12 producers by default and at most 32, leaving 8 of the 40 default tokens for `/ready` and
other server work. This margin is a judgement, not a measurement. `/health` needs no worker
token; `/ready` uses the same pool for its storage check without taking an MCP slot.

The caDSR lookup, registry, matching, form and code-map tools use upstream APIs.
Registry discovery reads the export folder's exact distribution row. The folder gives
local server time without a zone, so `generatedAt` carries no offset (for example
`2026-07-01T22:19`), not the ZIP file's HTTP timestamp. API content does not inherit that export date.

The five base URLs are one set. In `live` mode a base URL that is not given takes its production
default, and one that is given replaces that default. In `fixture` mode every one of the five must be given;
a missing one stops startup, naming it, rather than silently falling back to production. Explicit
origins are not checked against the [access policy](#upstream-access-and-ssis-transition). The
server adds the platform's own paths to each base URL. A setting set to an empty value is
rejected: unset it instead.

An item read from those endpoints in this call reports `servedBy: fixture` in fixture mode
and `servedBy: live` otherwise, even when live mode addresses a local stub. The configured
mode determines the label, not the hostname. NCIt index items and lookup's index fallback
remain `servedBy: index`; source, URL, upstream origin, release and any usable recorded retrieval
time are unchanged.
If a stored concept's retrieval time is missing, blank, or invalid, the item omits `retrievedAt`
and carries a warning; the server does not replace it with the current time.

### Compact tool mode

Compact mode keeps the descriptions of all the tools from filling the assistant's context: the server lists two
tools, `search_tools` and `call_tool`, and the assistant looks up the others when it needs them. It is worth it when
your MCP host puts every listed tool into the context of each conversation and only a few are used. It is not worth it
when the host itself loads tools on demand, or when you need the typed prompts, which compact mode leaves out; and
every tool that is new to the assistant costs one or two more calls, to find it and to read its schema.

Set `NCI_SIP_MCP_TOOL_MODE=compact` when the server starts; `typed` is the default.

**Size of the tool list:** in the default profile, `unified`, the answer to `tools/list` was 227,255 bytes in typed mode
(30 tools) and 4,349 bytes in compact mode (2 tools) on 27 December 2026. Counted was the whole line that the server
writes over stdio, without any upstream request. Without the output schemas,
which a host may keep from the model, the names, descriptions and input schemas alone were 102,527 and 878 bytes.

**Use:** call `search_tools` with `{"query":"concept details"}` to find a target.
Then pass its exact `name` as `query` with `"detail":"schema"` to inspect its argument and result
schemas. Search sees only permitted targets and makes no upstream requests. Searching does not
authorize execution. Send `call_tool` the arguments
`{"name":"get_concept","arguments":{"terminology":"ncit","code":"C4817"}}`, for example.
The result has the target's original shape, not an extra wrapper; its precise type is in the
typed tool reference. Signature errors name a nested field such as `arguments.code`.
Protected calls require both `call_tool` and the target's grants. Host consent for `call_tool`
may cover every permitted target; it does not override server policy.

| Compact search limit | Behavior |
| --- | --- |
| Query: 128 Unicode code points | Blank after trimming or longer than the limit is `invalid_request`; the input is never shortened. |
| Summary: 5 results | Exact name, then prefix, then keyword overlap. `truncated` means refine the query; there is no cursor. |
| Summary excerpt: 160 Unicode code points | A cut excerpt sets `summaryTruncated`. |
| Schema detail: 64 KiB | A permitted exact name returns both schemas or `bound_exceeded`; no partial schema. An unknown or hidden name returns an empty success. |

### Local listener handover

A local launcher on macOS or Linux may bind and listen once, retain that socket across server
restarts, and pass its descriptor to each child using `pass_fds`. Set `NCI_SIP_HTTP_FD` to the
inherited descriptor number and set `NCI_SIP_HTTP_HOST` and `NCI_SIP_HTTP_PORT` to its bound
address. The child serves that listener and closes its copy when serving ends; the launcher
keeps its copy until final shutdown. The setting applies to HTTP serving only; a CLI transport
override is applied before checking that restriction. Other CLI commands do not take the socket.

This is a project-specific interface, not the systemd or launchd activation protocol, and it
does not pass descriptors into Docker containers. The launcher is trusted: the server cannot
prove where a descriptor came from. Before serving any request, it rejects malformed or negative
descriptor numbers, closed descriptors, non-sockets, non-TCP or non-IPv4/IPv6 sockets, sockets
that are not already listening, and listeners whose bound address differs from the configured
host and port. Hostnames are resolved in the listener's address family; the bound address must
match a resolved address exactly, including the port. Host, Origin and authentication controls
still apply. Takeover marks the descriptor non-inheritable so later child programs do not
inherit it. Unset the variable for normal host/port binding.

## Limits and reasons

The server enforces these limits. Tool schemas publish bounds on tool input, not
[administrator limits](#administrator-limits). For those limits the table gives evidence
for the defaults; change them only with the agreement named above. Text lengths count Unicode code
points per scalar, including each nested string. Oversized text input is refused with
`invalid_request` before upstream or index work, never shortened; upstream content is preserved.
Oversized nested sample/permissible-value lists are also refused before any upstream call,
never truncated; omitted and empty lists retain their meaning.

| Limit | Value | Reason / what to reassess before changing it |
|---|---|---|
| Outbound starts per API group | Configured share per sliding second | Many calls share one allowance. Count peak senders and remeasure waits and refusals with the provider before changing shares. |
| Concurrent calls per API group | 8 | At the defaults, leave four of 12 shared slots for other work when one API is slow. Remeasure slot use and refusals across API groups before changing the default. |
| API overload pause | 2 s minimum, 180 s maximum per response | Skip two windows. Allow longer provider advice without letting one response block the group indefinitely. |
| Open sessions per verified principal | 4 per server | Governed stateful HTTP only: two clients plus reconnects. Extra openings get HTTP 503. Remeasure concurrent openings and retained session memory before raising the default. |
| Call deadline (`NCI_SIP_CALL_DEADLINE_SECONDS`) | 50 s default | Leaves headroom below common 60 s client timeouts; weigh client/gateway timeouts before raising it. One stalled body read can overrun by at most the socket timeout chosen at request open: `min(timeout, remaining)`, with `timeout` set by `NCI_SIP_TIMEOUT_SECONDS` or `NCI_SIP_MATCH_TIMEOUT_SECONDS` for matching ([A5.2](docs/specification.md#a5-result-bounding-truncation-and-traversal)) |
| Tool starts per process | 290 per sliding 1,000 ms | The [fixed-arrival replay](https://github.com/CBIIT/nci-sip-mcp/issues/1383#issuecomment-7929870678) showed that 207 would have refused supported starts. Remeasure fast serial starts and shared-client bursts before changing the default. |
| Concurrent MCP tools and resource reads per process | 12 | Local overload protection through worker exit, not a provider quota or a fairness guarantee. Remeasure worker lifetimes and readiness under shared load before changing the default. |
| Plain argument text in an audit record | 256 Unicode code points | Codes, versions and choices are shorter (longest recorded code: 47); longer text is refused input and appears as its `sha256`. Reassess if a real identifier is longer |
| Plain argument list in an audit record | 32,768 characters | An accepted list of codes stays below the 7,000-byte request; a longer list than this appears as its `sha256`. Reassess if a tool sends plain lists in a request body |
| Unclassified arguments with an audit entry of their own, per call | 32 | Bounds the audit work of a call that will be refused; no tool has more than 10 arguments. A call with more gets one `unclassifiedArguments` entry with their `count` and one `sha256`. Reassess if a tool needs more arguments |
| Outbound attempts per tool call | 200 | Shared across origins, release discovery, retries and child calls. Deadline and local request bounds are checked first. If neither stops the call, the shared count refuses attempt 201 before sending it: `bound_exceeded`, `bound: requests`, `limit: 200`, `reached: 200`. Index operator commands are excluded ([A5.2](docs/specification.md#a5-result-bounding-truncation-and-traversal)) |
| HTTP shutdown drain | 20 s | How long running requests may go on after SIGTERM before they are cancelled; not a request timeout. A running call can hold the process up to the call deadline, so allow a longer termination grace period ([transport](docs/transport.md#admission-and-readiness)) |
| `search_concepts.query` | 1,000 | Search phrases, with bounded search work; reassess real queries and encoding ([field reasons](spec/tools.yaml)) |
| `search_concepts.property`, `propertyValue`, `subset` | 1,000 each | Single-filter input-work bound, aligned with the query allowance, not an EVS maximum; remeasure real names/values and combined encoded URLs ([field reasons](spec/tools.yaml)) |
| `list_mapset_entries.limit` | 200 default, 1000 maximum | Aligned with `expand_value_set`. One 1,000-row ChEBI page used 404,114 bytes and 2.26 s on 21 December 2026; this excludes the detail read. Remeasure larger rows and combined detail/page calls before raising either limit ([reason](spec/tools.yaml)). |
| `get_data_element.questionText` | 2,000 | July 2026 preferred-question-text maximum was 1,011 (CDE 6148373 v1); snapshot gaps warrant headroom; remeasure broader exports ([hashes and reason](spec/tools.yaml)) |
| `ground_value.text`; CDE-match `entities[].name`, `userTip`, `permissibleValues[]`; `match_value_meanings.values[]` | 2,000 each | Short grounding/matching inputs, with bounded body work; reassess legitimate inputs ([field reasons](spec/tools.yaml)) |
| Dictionary `columns[].name`, `description`, `sampleValues[]` | 10,000 each | Richer dictionary metadata in bodies; reassess real dictionaries and matching work ([field reasons](spec/tools.yaml)) |
| `harmonize_data_dictionary.columns[].sampleValues` | 10 per column | Provisional owner-selected aggregate-work limit; existing vmMatch batches stay unchanged. Latency supports caution, not measured capacity or a deadline guarantee; remeasure representative total inputs after response times improve ([#797](https://github.com/CBIIT/nci-sip-mcp/issues/797)) |
| `match_data_elements.entities[].permissibleValues` | 10 per entity | Separate provisional owner-selected policy, not measured CDE Match capacity; vmMatch timing does not establish it. Values can affect matching; remeasure representative total inputs after response times improve ([#797](https://github.com/CBIIT/nci-sip-mcp/issues/797)) |
| URL-carried free text: complete encoded request target, including filters/pins | 7,000 bytes | Existing conservative EVS policy (HTTP 400 observed at 8,046 bytes); caDSR is conservative server policy, not measured capacity; remeasure deployment capacity and encoding ([evidence](ARCHITECTURE.md#public-concept-batches), [policy](spec/tools.yaml)) |
| Local lexical FTS expression | First 64 tokens, in order | Bounds FTS work; reassess ranking/cost; vector search uses the whole text ([search contract](spec/tools.yaml)) |
| `find_data_elements_for_concept` descendant closure | 1,000 distinct concepts, start included | Counted before any data-element join; above the fixed bound is `bound_exceeded` (`closure_concepts`), not partial content. Exact-code calls do not count closure. Owner-selected work policy, not platform capacity; remeasure closure-check time against the call deadline before changing it ([reason](spec/tools.yaml)) |
| Entries of any one list or object in tool arguments | 1,000 | Validation reports on every wrong entry, so a small request could use hundreds of times its size in memory. The longest accepted list is 650 codes; remeasure the memory of a refused call before raising it |
| Nesting of a JSON argument on the command line | 100 levels | Deeper JSON is a usage error (exit code 2). The code that reads the value is recursive and fails at about 1,000 levels; no argument needs more than three. Before raising it, run a command with an argument at the new depth |
| `index-build` release archive (`MAX_ARCHIVE_BYTES`) | 256 MiB | The 26.09d archive is 45,866,376 bytes; four times that leaves room to grow. A larger reply is `bound_exceeded`. Remeasure when an archive passes 128 MB |
| `index-build` archive member (`MAX_MEMBER_BYTES`) | 3 GiB | The 26.09d `Thesaurus.owl` is 753,577,794 bytes; the bound stops a member that expands without limit. Remeasure when a member passes 1.5 GB |
| Codes, ids, releases, versions and terminologies in tool arguments | 256 Unicode code points | `commons` included. They reach upstream paths, answers and audit records; the longest recorded code has 47. Longer text is `invalid_request`. Recheck published codes before lowering it |
| Name repeated in a refusal | 256 characters, then `…` | Argument, tool and prompt names the caller chose; a request can carry a name of megabytes. The bound of an identifier, and longer than every declared name. Recheck the declared argument paths before lowering it |
| Resource URI | 2,048 characters | The longest URI of a resource holds two identifiers of 256 characters, each percent-encoded as three. Longer URIs are `invalid_request` before any lookup and are not repeated; under a caller policy, a caller without the grant gets the usual denial instead. Recheck the resource templates before lowering it |
| One caDSR match header (a filter, or all of `terminologyScope` joined) | 1,000 characters | These arguments travel as HTTP headers. Longer text is `invalid_request`. Server policy, not a measured caDSR maximum; recheck real context names and scopes before raising it |
| Entries in any one HTTP request | 10,000 | Counts each opening bracket and comma outside text. The body is parsed whole before any argument check, and nested lists multiply the limit for one list. Larger requests get HTTP 413. The largest call the input schemas allow has under 2,000; re-measure the health check before raising it |
| HTTP `initialize` request, stateful sessions | 65,536 bytes | A session keeps this client data until it ends; larger requests get HTTP 413. The size leaves room for an embedded client icon; stateless mode keeps nothing and has only the body limit |
| Entries in an HTTP `initialize` request, stateful sessions | 256 | Many small entries cost over 20 times their size in memory; more get HTTP 413. Real requests have a few dozen at most; reassess with a real client that needs more |
| Supplied `_meta.correlationId` | Full match `[A-Za-z0-9._:-]{1,128}` | Header-safe, bounded audit context; reassess transport/audit budgets; invalid values are refused under a fresh safe ID without echoing them ([A6.2](docs/specification.md#a6-audit-context-correlation-and-telemetry)) |

Connection-level timeout refresh is deferred until EVS/caDSR live timings show a mid-body
stall: none has been observed, and custom HTTP/HTTPS connections add TLS-sensitive complexity.

## Build a small local index

The full NCIt concept universe is large. The complete local guide owns the released sample and
required-index server sequence. From a checkout, use:

```bash
pdm run nci-sip-mcp index-sample C3262 C2991 C40704 C153397 C116938
pdm run nci-sip-mcp search "kinase inhibition"
pdm run nci-sip-mcp evaluate
```

`index-sample` adds concepts to the index while the configured channel's release stays the
same. Each concept keeps the `retrievedAt` time of its own EVS batch. After a new
release, the next `index-sample` activates a snapshot
with the concepts it names. The previous build remains available for rollback.
Samples use their own data directory; `index-sample` is refused while the directory holds a
production build being written or already complete, active or not. A production build still downloading
is not in the store yet. The command does not see an index of an earlier server version.
`index-sample` rejects a concept without a boolean `active` flag with `upstream_unavailable`.
The active index stays in service.

`index-build --release 26.12d [--sha256 HEX]` builds all of NCIt from the stated OWL archive of
that release on the EVS file server (`NCI_SIP_EVS_FTP_URL`), never from the latest alias and
without EVS REST requests. A name the server does not have is `not_found`; a file declaring another
release is `release_mismatch`; a digest (64 lowercase hexadecimal characters) that differs is
`invalid_request`. Nothing is imported
then. Each concept carries what the file states. `active` is false exactly when a status is
`Retired_Concept`; a concept with two or more statuses has no `status`, and `statuses` lists them
all in file order. Each concept also has an optional derived `stage`. An archive record's
`owl:deprecated=true` mark, a source property with that value, or `Retired_Concept` status
means `retired`; otherwise Obsolete and Deprecated statuses mean `obsolete` and `deprecated`. An
archive-built index uses its archive mark; a REST-built index uses a property recorded in the stored
item. A live call uses the property only when EVS returns it in that call; no extra read or warning
is made if it is absent. `get_concept` and `get_concepts` use it for stage when `include` selects
`properties` or `semanticType`, but only `properties` includes it in the result. Hierarchy,
neighborhood, and cohort reads do not fetch it. After those markers and statuses, live `active=false`
means retired; missing and unknown statuses otherwise map to `active`. A live or REST-built result
can differ from an archive-built result when it does not carry the property. Stage is absent when
the source gives no active value, status, or deprecation marker; it is also omitted from code-only
results and retired-code replacement summaries. Stage does not change `active`, `status`, or
`statuses`.
`deprecatedWithoutRetiredStatus` counts deprecated concepts that stay active.
Retired-only search keeps a returned concept whose status and `active` flag conflict, preserving
both and adding a warning to that concept. A source-level status-filter mismatch remains an error.
The check is page-scoped; the server does not scan all matching concepts before reporting
`totalKnown`. A missing, blank, or invalid stored retrieval time is omitted with a warning, never
replaced with the current time. `search` only sees what has been indexed; no MCP tool builds the
index.

For a full release, follow the [NCIt semantic index guide](docs/ncit-semantic-index.md#build-evaluate-and-activate):
release reconciliation, separate field embeddings, calibrated evaluation, explicit activation and
rollback. Samples are not full evaluated candidates. The public manifest contains `terminology`,
`version`, `concepts`, `embedding` (`provider`, `model`, `dimensions`), `builtAt` and `provenance`.

Until the index is rebuilt after a new release, CLI `search` keeps serving
the old release (named in the `provenance.release` of each hit), and `lookup` fails with
`release_mismatch` for every code unless `--live-only` is given.
MCP `search_concepts` in semantic/hybrid mode requires the caller's release to match the index; `get_concept`
reads the caller's pinned release directly from EVS.

Embedding provider/model/dimensions must match the index, and so must the model revision: a build that stores one is refused when the serving
revision differs or cannot be determined, and a build that stores none is served with a warning
record (see [model revision](docs/ncit-semantic-index.md#model-rationale-and-reproducibility-limits)). The guide covers
[offline rebuild](docs/ncit-semantic-index.md#rebuilds-and-future-handover), including evaluation.
Opening the index never re-embeds it.

An update from a version that kept its index in `nci_si.sqlite3` needs a new index. Until it is built, semantic
and hybrid search are missing: follow [Move from an earlier version](docs/ncit-semantic-index.md#move-from-an-earlier-version).

## Usage examples

These results were captured from live EVS on 2026-10-05, pinned to release 26.09d.
The search uses the five-concept index built above. Resolve a release again before using
these calls against a later upstream release.

### Look up a concept

User prompt: "What is the NCI Thesaurus concept C4817?"

Call:

```json
{"tool": "get_concept", "arguments": {"terminology": "ncit", "release": "26.09d", "code": "C4817", "include": ["definitions", "semanticType"]}}
```

Result:

```json
{
  "code": "C4817",
  "terminology": "ncit",
  "name": "Ewing Sarcoma",
  "active": true,
  "provenance": {
    "release": {
      "terminology": "ncit",
      "identifier": "26.09d"
    },
    "source": "evs_rest",
    "servedBy": "live",
    "retrievedAt": "2026-10-05T11:59:15.999443Z",
    "correlationId": "be6137dd1cc142cbadb3bca24d3cde16",
    "sourceUri": "https://api-evsrest.nci.nih.gov/api/v1/concept/ncit_26.09d/C4817",
    "upstream": {
      "terminology": "ncit",
      "version": "26.09d"
    }
  },
  "status": "DEFAULT",
  "definitions": [
    {
      "definition": "A malignant neoplasm of the bone, or the soft tissue adjacent to bone, that is comprised of primitive neuroectodermal cells.",
      "code": "P325",
      "type": "ALT_DEFINITION",
      "source": "NICHD"
    }
  ],
  "semanticType": [
    "Neoplastic Process"
  ]
}
```

The result is shortened: the concept has two further definitions.

CLI `search` and `lookup` show the EVS `active` flag and nonempty `conceptStatus` as
`status` when supplied, including on lookup fallback. No MCP result carries the full EVS
`raw` payload, to keep MCP context compact. The
CLI adds it to `search` and `lookup` with `--include-raw`, for debugging:

```bash
pdm run nci-sip-mcp lookup C3262 --include-raw
```

### Search the local index

User prompt: "Which indexed concept best matches kinase inhibition?"

Call:

```json
{"tool": "search_concepts", "arguments": {"terminology": "ncit", "release": "26.09d", "query": "kinase inhibition", "mode": "hybrid", "limit": 1}}
```

Result:

```json
{
  "results": [
    {
      "concept": {
        "code": "C40704",
        "terminology": "ncit",
        "name": "Receptor Tyrosine Kinase Inhibition",
        "active": true,
        "provenance": {
          "release": {
            "terminology": "ncit",
            "identifier": "26.09d",
            "date": "2026-09-28"
          },
          "source": "evs_index",
          "servedBy": "index",
          "retrievedAt": "2026-10-05T11:59:13.792416Z",
          "correlationId": "bce00f09f12d456bad1ab270f7f3b908"
        },
        "status": "DEFAULT"
      },
      "score": 0.969251231258575,
      "matchedOn": "definition"
    }
  ],
  "totalKnown": 5,
  "nextCursor": "opaque-continuation-token"
}
```

The example token is illustrative. Continue with the actual returned `nextCursor` as `cursor`,
keeping the other arguments unchanged; the final page has no `nextCursor`. When EVS changes the
order of a lexical or typeahead search between two pages, a concept can appear twice and another
can be left out. The search is not stopped, so compare the codes when you join pages. Pages are not
truncation. Cursors are advisory and unsigned; their arguments, release and any indexed build
identity are revalidated on every use. An index activation, even for the same release,
expires indexed search cursors. An MCP first page stays pinned to its selected release while
queued and retries once only on a replacement that serves it; otherwise `release_mismatch` names
a served release or advises the operator to rebuild and activate the requested one. A command-line
search without a release starts on the active index and, after an eligible failed attempt, retries
on the index active at retry, even if its release changed.
Each indexed search page rescans the corpus.
Stateless HTTP resolves an omitted release on every call; pass `release` explicitly to avoid
repeated discovery and keep content stable (X-22, A3.1).

### List the subtypes of a concept

Traversal can be tested from the terminal before using MCP:

```bash
pdm run nci-sip-mcp traverse C3262 \
  --max-depth 1 \
  --max-edges 100 \
  --edge-type role \
  --relationship-name Disease_Has_Abnormal_Cell
```

User prompt: "Which concepts are the direct subtypes of Neoplasm?"

Call:

```json
{"tool": "get_concept_neighborhood", "arguments": {"terminology": "ncit", "release": "26.09d", "code": "C3262", "depth": 1, "kinds": ["child"]}}
```

Result:

```json
{
  "nodes": [
    {
      "code": "C3262",
      "terminology": "ncit",
      "name": "Neoplasm",
      "active": true,
      "provenance": {
        "release": {
          "terminology": "ncit",
          "identifier": "26.09d"
        },
        "source": "evs_rest",
        "servedBy": "live",
        "retrievedAt": "2026-10-05T11:59:16.016561Z",
        "correlationId": "7dc2d742beb84b8084b1ede2628a9579",
        "sourceUri": "https://api-evsrest.nci.nih.gov/api/v1/concept/ncit_26.09d/C3262",
        "upstream": {
          "terminology": "ncit",
          "version": "26.09d"
        },
        "depth": 0
      },
      "status": "DEFAULT"
    },
    {
      "code": "C4741",
      "terminology": "ncit",
      "name": "Neoplasm by Morphology",
      "active": true,
      "provenance": {
        "release": {
          "terminology": "ncit",
          "identifier": "26.09d"
        },
        "source": "evs_rest",
        "servedBy": "live",
        "retrievedAt": "2026-10-05T11:59:16.016561Z",
        "correlationId": "7dc2d742beb84b8084b1ede2628a9579",
        "sourceUri": "https://api-evsrest.nci.nih.gov/api/v1/concept/ncit_26.09d/C4741",
        "depth": 1,
        "relationship": {
          "kind": "child",
          "name": ""
        },
        "direction": "in",
        "polarity": "positive",
        "upstream": {
          "terminology": "ncit",
          "version": "26.09d"
        }
      },
      "status": "Header_Concept"
    }
  ],
  "edges": [
    {
      "sourceCode": "C4741",
      "sourceTerminology": "ncit",
      "targetCode": "C3262",
      "targetTerminology": "ncit",
      "provenance": {
        "release": {
          "terminology": "ncit",
          "identifier": "26.09d"
        },
        "source": "evs_rest",
        "servedBy": "live",
        "retrievedAt": "2026-10-05T11:59:16.016561Z",
        "correlationId": "7dc2d742beb84b8084b1ede2628a9579",
        "sourceUri": "https://api-evsrest.nci.nih.gov/api/v1/concept/ncit_26.09d/C3262",
        "depth": 1,
        "relationship": {
          "kind": "child",
          "name": ""
        },
        "direction": "in",
        "polarity": "positive"
      }
    }
  ],
  "truncation": {
    "occurred": true,
    "bound": "depth",
    "limit": 1,
    "reached": 1,
    "omitted": 56,
    "exact": false
  }
}
```

The result is shortened to the seed, one subtype and the edge between them: the full
result holds four nodes and three edges, and the `truncation` record is as returned.

## Filter EVS searches

`search_concepts` accepts one EVS property code or name with one exact `propertyValue`, and
one NCIt `subset` code or `*` (belongs to at least one subset). Selectors are scalars, not
lists. `query` may be omitted only with both property fields:

```json
{"terminology":"ncit","property":"FDA_UNII_Code","propertyValue":"R16CO5Y76E"}
```

Add text or a subset to narrow the same request, for example:

```json
{"terminology":"ncit","query":"acetylation","subset":"C157225","mode":"lexical"}
```

Every property-filtered call reads EVS's property catalogue for the pinned release. Codes and
names are matched exactly and case-sensitively; the catalogue is not cached across calls.
Unknown properties are `invalid_request`; a known property with no matching value is empty
success. `get_concept` with `include: ["properties"]` shows valid names. Property/value text
is not trimmed or case-folded. Both catalogue and search requests count in the existing
deadline, request budget and completion audit; filter arguments are hashed in diagnostics.

On every filtered EVS page, even an empty page or continuation, a missing, unreadable or
different filter in EVS's reported `parameters` returns `upstream_unavailable`. The property
code or name, subset and concept status must each be echoed as a list containing only the
exact string sent. The property value must be echoed as the exact string. This checks what
EVS reports, not whether it applied the filter. Unfiltered and local-index searches are unchanged.

Filters work in lexical/typeahead only. For semantic/hybrid, remove filters and keep the ranked
results whose membership `get_concept_subsets` or `expand_value_set` confirms, or resend in
lexical/typeahead mode to filter by words. Subset without text or a complete property pair is
invalid; `expand_value_set` lists members. Subset on another terminology is invalid before
network work. Property alone, REST paged subset members and full concept history are not
offered; existing FHIR expansion remains available.

In the [7 December 2026 check](https://github.com/CBIIT/nci-sip-mcp/issues/294#issuecomment-7488459307)
of NCIt 26.11e subset `C157225`, intersecting only the top 200 unfiltered results retained
0 `kinase inhibition` hits in either semantic or hybrid mode and 10 semantic / 7 hybrid
`acetylation` hits, not the subset's global top K.

**Visible provenance change:** lexical/typeahead hits and empty pages now name the actual
search-page URL in `sourceUri`, including text, type, paging, status and filters, rather than
a concept address. Other tools' URLs are unchanged. Cursors bind the exact selectors; null
and omission are the same absence, while changing or removing a selector cannot continue
the old search. Unicode cursor encoding retains the existing limit and reads older tokens.

## Provenance and truncation

Every item a tool returns carries a `provenance` record (the specification's
`provenance` record, in camelCase). Items are a looked-up concept, each hit's concept of a
search, each node and edge of a traversal, the release report and the index manifest (which
`index-sample` and the release report's `active_index` also print, with the same record). A result
with no item (a search that finds nothing) carries the record itself; a result with items does
not. The same fields everywhere:

| Field | Value |
| --- | --- |
| `release` | `{terminology, identifier, date?}` of the terminology release the item was read from; `date` is left out when the supplying surface gave none. `list_mapsets` omits `release`: mapsets have their own versions. Graph provenance uses only the NCIt graph's version/date and omits `release` entirely when its version is absent. EVS concept provenance still requires a release |
| `source` | `evs_rest` for EVS REST, `evs_fhir` for EVS FHIR expansion, `evs_index` for the local NCIt index |
| `servedBy` | `live` or `fixture` for a configured-upstream read, following `NCI_SIP_UPSTREAM_MODE`; `index` for local NCIt content. The record also permits `cache`; the current lookup fallback reports `index` |
| `retrievedAt` | When the item was retrieved; for an indexed concept, when it was read from EVS for the index, which a rebuild does not change |
| `sourceUri` | The upstream URL read for the item or resource, including query parameters. A cached upstream answer retains its original URL. Absent on NCIt index items and when no upstream URL was read |
| `correlationId` | The call's `_meta.correlationId`, or one the server generated; the same in every item of the call and in the error record |
| `upstream` | Origin fields the platform supplied, unchanged, including in a cached upstream answer. Joined handling may bundle those fields with their actual request origins: GDC values name the map row and separately read map-set record/URI; grounding retains that GDC origin even for an empty hop. Result-level provenance retains the origin of the concept, mapset or graphs read even when no rows match. Absent on NCIt index items and where no answer supplied origin fields (release reports, caDSR call-level provenance and empty search pages) |
| `attribution` | Licence or copyright text supplied upstream for that item. Omitted when none was supplied; an edge's licence is not copied onto its target concept |
| `archive` | The address of the NCIt release archive an index item was built from; present only on items of a build from a release archive, and in the `index-build` result's manifest |
| `member` | The archive member the item was read from (`Thesaurus.owl`); present exactly where `archive` is |
| `sha256` | The archive's SHA-256 in lowercase hexadecimal, computed on download; present exactly where `archive` is |
| `graphs`, `registry` | The graph-joined tools name both graph identities; cross-domain results include `registry` where caDSR content participates. An unpublished registry has no invented release identifier |

**caDSR citations:** cite each item's own `publicId`, `version` (where supplied),
`dateModified` and the response's `retrievedAt` together. caDSR can edit a version in place;
exact reproduction requires that day's export. Permissible values have dates but no version.
`include: ["dataElementConcept"]` adds DEC, object-class and property identities/dates only;
their concepts stay in `conceptAssociations`, which also includes `representationTerm`.
The representation identity remains in raw `valueDomain`. API derivations preserve upstream
array order and duplicates, exposing one boolean `primary` from explicit Yes/No and optional
integer `displayOrder`; neither array position nor order determines primary.

**Breaking metadata change:** omitted caDSR scalar fields now stay absent rather than being
filled with null; explicit null remains null. This applies to element, search/match and form
records and CRDC names. Included API derivations (object class, property, representation term
and value meaning) now return `upstream_unavailable` for missing or non-Yes/No primary flags,
or a supplied `displayOrder` that is not a trimmed integer string. Required identities/statuses
still fail closed. Raw value-domain and form
module/question metadata remain upstream pass-throughs.

Graph-derived `dataElement.longName` is present unchanged only when the public ID has
exactly one distinct graph label; otherwise it is absent. A unique label makes no
current-version claim. Call `get_data_element` with an explicit version for that version's name.

Exact `find_data_elements_for_concept` and grounding hops query caDSR concept references,
so Shared SI NCIt hierarchy lag does not refuse them. Both actual graph identities and dates
remain required; an omitted optional NCIt version stays absent. With `expandDescendants: true`,
the hierarchy version must match the pinned EVS release: a difference is `release_mismatch`,
an absent version is `release_not_available`. EVS concept reads remain release-pinned.
`get_concept_for_permissible_value` reads caDSR's data element API and selects only the
value meaning's explicit primary flag. Optional `version` selects the caDSR item version;
omitting it uses the API's latest. `release` still selects NCIt. The tool makes no graph calls.
Both successful result shapes include `derivations` from the exact caDSR value rows. Each
group names its permissible value, value meaning and ordered concepts. Only identical groups
collapse. The EVS concept remains primary-only; qualifiers are not resolved.
Association and value-meaning concept references expose exact upstream `evsSource` as
`terminology`: observed sources include `NCI_CONCEPT_CODE`, `CTCAE_CODE`, `RADLEX_CODE`,
`NCI_META_CUI`, `UMLS_CUI` and `LOINC_CODE` (#368, 25 October 2026). Unknown strings pass
through; omitted stays absent and explicit null stays null. Only exact `NCI_CONCEPT_CODE`
with a standalone NCIt code resolves through EVS. Other primaries return `conceptReference`,
`unresolvedReason`, `permissibleValue` and caDSR-only `provenance`. Reasons, in precedence
order: `compound_code`, `missing_source`, `non_ncit_source`. Compound `code::value` stays
intact. Unresolved references make no NCIt concept request; release discovery and both child
permissions still apply.

**Breaking change (#367):** this tool's provenance no longer has `graphs` or
`upstream.graphs`. For resolved results, `upstream.cadsr` holds the producing API item's
provenance alongside the EVS origin fields. Unresolved results retain the caDSR item's
provenance directly, without an EVS origin or an `upstream.cadsr` wrapper.
Secured callers now need `get_data_element` as well as `get_concept`
child permission. Both are checked before reads, and permission expiry after caDSR blocks EVS.

EVS's `active` flag is not a claim that a concept is current: recorded C65159 is
`Obsolete_Concept` with `active: true`. Status text is preserved unchanged. Compact EVS
descendant entries carry neither status nor active; tools that return full node status read
the concept separately. `resolve_retired_code` copies optional `action` and `date` strings
from each producing replacement row, without parsing dates or borrowing adjacent events.
A retirement row without `replacementCode` produces no replacement record.

The fact audit's copied-name/retired-code observation remains context for future alignment
work; these tools do not compare names across EVS and caDSR to infer a replacement.

An item reached by traversal adds `depth` (an edge has that of the node it reaches; the start
codes have 0); and, for any item but a start code, `relationship` (`kind` and `name`; for a role
or association the name is upstream's type, without which the call is `upstream_unavailable`, and
the `code` is present when upstream supplied one; a hierarchy link has the kind `parent`, `child`
or `descendant`, an empty `name` and no code), `direction` (`out` or `in`, the way the edge type is followed) and `polarity`
(`negative` for configured NCIt exclusion roles, R135 to R142 by default, otherwise
`positive`). Polarity follows the relationship code. Other terminologies have no exclusion
set today. A node carries the provenance of the edge that first reached it.

A tool that bounds its result returns `truncation`. It is `{"occurred": false}` when nothing
was cut. Otherwise it holds `bound` (`results`, `depth`, `nodes`, `edges`, `kind_budget`, `requests`,
`upstream_cap` or `deadline`), `limit`,
`reached`, `omitted` (always a number) and `exact` (false where `omitted` is a lower bound). A
traversal reports the first bound that dropped something; it counts the concepts or edges it
dropped, not those beyond them, so `exact` is false. `upstream_cap` is a concept whose relations
or descendants exceeded `NCI_SIP_EVS_MAX_RESPONSE_BYTES`: `omitted` counts such concepts, and the
log names them. CLI search reports `results` when `limit` left scored concepts out; `exact` is true
where every candidate was scored. MCP search pages with `nextCursor` instead of truncating.
`kind_budget` counts new nodes omitted by the first exhausted kind. `requests` counts
unread work as a lower bound; when the number of relations left out for a kind is
unknown, its record gives `omitted: 0` and `exact: false`.

```json
{"occurred": true, "bound": "nodes", "limit": 3, "reached": 3, "omitted": 2, "exact": false}
```

## MCP Tools

Clients may display a tool's human-readable title in pickers and approval prompts; calls still
use its programmatic name. These display labels are separate from schema titles.

Every parameter of every tool is described in the served input schema, with an example, its default
and its maximum where it has them, text `maxLength`, its stated form (`pattern`) and its list limits
(`minItems`, `maxItems`); the schema closes the argument set, and that of each nested record (`additionalProperties: false`),
and carries no generated titles.
A parameter caDSR does not serve yet says so there, with its requirement identifier, and is left unset.

For NCIt content tools, omit `release` (or use `null`) to resolve the configured monthly/weekly
channel once per call. The first implicit release stays pinned for a stateful handshake HTTP
session or stdio connection. Sessionless 2026-07-28 HTTP resolves per call even in stateful mode;
pass the release from the first result's provenance explicitly to keep content stable. An explicit release
applies only to that call and never changes the session pin. Other terminologies require an
explicit release. If EVS withdraws the session release, start a new session or name a release;
the server never silently switches it. EVS cursors bind the effective release. For example, call
`get_concept` with `{"terminology": "ncit", "code": "C3262"}`. EVS results still name their release.

**Exact graph exception (X-22):** `find_data_elements_for_concept` without `release` or
`expandDescendants` reads Shared SI independently of EVS. Its provenance reports only the
NCIt graph's version and date, or omits `release` entirely when the graph supplies no version.
It neither discovers an EVS release nor sets, uses as its release or changes an existing EVS
session pin. Both actual graph identities remain present. An explicit `release` must match
the graph's NCIt version even for exact reads: a difference is `release_mismatch`, an absent
version is `release_not_available`, before graph content rows are read. Expansion retains
EVS release selection and graph alignment. `ground_value` keeps normal EVS selection for
its concept; its graph hops and result-level graph provenance follow the graph rule separately.
Exact unpinned graph cursors bind the original arguments, both graph identities and the
retrieved content snapshot instead of an EVS release. Keep `release` omitted when continuing
such a cursor. In grounding, `concept.provenance.release` names the EVS release; the
result-level graph provenance does not.
Unpinned exact graph calls retain `ttlMs: 0`, `cacheScope: private` without resolving EVS.
An answer that the call deadline cut has `ttlMs: 0`: a repeated call can return more.
Matching NCIt versions do not establish caDSR graph freshness; use `get_release_alignment`
to inspect the independent dataset dates.
EVS CLI invocations and HTTP calls without a session resolve independently. Discovery operations
remain fresh, and resource URIs keep an explicit release. Completion audit records name the
EVS selection as `explicit`, `session-held` or `freshly-resolved`. Implicit EVS calls and
unpinned exact graph calls use `ttlMs: 0` / `cacheScope: private`; explicit-release calls
retain their existing cache class (short/public for graph joins, long/public for EVS content).
An explicit content pin has no `channel` field in the audit's selected release, never a null
channel. Real discovery channels and the release metadata resource's channel remain unchanged.

Bounds above their maxima clamp, and invalid arguments are `invalid_request`. Live concept and
graph reads accept any EVS terminology: NCIt codes follow their C-number form and other codes are
encoded as one path segment. Unusable concept identifiers are refused before platform access.
Matching header filters must be printable ASCII, and entity and value text is sent unchanged.
`filters.context` takes one context: a comma is refused, because caDSR would read several.
The former `ncit_*` tools and `cadsr_status` are not served.

The tools, generated from `spec/tools.yaml` by `pdm run quickstart-tools`:

<!-- tool-summaries:begin -->
| Tool | Group | What it does |
|---|---|---|
| `resolve_release` | EVS | Which release of a terminology is current, for NCIt by channel (without one, the channel configured, A3.6.2), for a terminology without channels its sole latest release, with channel absent; called explicitly for discovery; NCIt content calls may instead omit release under X-22. |
| `get_concept` | EVS | One concept with the detail selected, its unchanged active/status fields where supplied, and its derived stage from active, status, or an `owl:deprecated=true` property in the EVS response. That property contributes to stage only when include selects properties or semanticType; only `properties` includes it in the result. No extra read or warning is made if EVS omits it. |
| `get_concepts` | EVS | Many concepts in one platform call, with the detail selected, unchanged active/status fields where supplied, and a derived stage from active, status, or an `owl:deprecated=true` property in the EVS response. That property contributes to stage only when include selects properties or semanticType; only `properties` includes it in the result. No extra read or warning is made if EVS omits it. A code containing a comma is invalid in a batch; use get_concept for that code. |
| `search_concepts` | EVS | Ranked search of a terminology; semantic and hybrid from the interim NCIt index (M4.1). Local lexical candidate selection uses the first 64 tokens in order to bound FTS work; only longer token sequences change lexical/hybrid ranking; vector search uses the whole text. Retired concepts are returned with the others (retired include, the default, as the platform returns them), or alone (retired only), where retirement is a concept status the search can select: the listing's metadata.retiredStatusValue is among its metadata.conceptStatuses, and that status is what is sent. On 2 October 2026 this holds for NCIt alone. Every mode takes the same two values. A returned record whose status and active flag conflict with the requested retired status is kept, with both values unchanged and a warning on that concept; it does not discard the page. A response-level status-filter echo mismatch remains an error. The check is page-scoped, and totalKnown is not rescanned. An MCP first-page retry never changes its selected release; a replacement must still serve it. Search cannot leave retired concepts out: the platform offers no such selection, and each result's active and status let a caller drop them itself. Each concept includes a derived stage, leaving active and status unchanged. An archive's top-level deprecation mark, a returned `owl:deprecated=true` property in the EVS response, or Retired_Concept status means retired; Obsolete and Deprecated statuses follow, then live active=false, otherwise stage is active where there is source evidence. Archive-built indexes use the archive-level mark; REST-built indexes use a property recorded in the stored item. Live search uses the property only when EVS returns it. Search does not request properties specially; no extra read or warning is made when the property is absent, so a short search hit may differ from a detailed concept read that requests properties or semantic type. A semantic or hybrid result from an index built from a release archive has no status when the file gives two or more status values; statuses then lists them all in file order. Lexical and typeahead accept one property code/name with one exact propertyValue, and one NCIt subset code or the single * (belongs to at least one subset), conjoined with any text. query may be omitted only with both property and propertyValue. Property names are compared exactly and case-sensitively with EVS's property catalogue for the pinned release, read anew in each property-filtered call; an unknown property is invalid_request with guidance to get_concept include properties. A known property with no matching value is empty success. Property alone is not offered; propertyValue alone is invalid_request. Subset alone is invalid_request naming expand_value_set for listing members; subset on another terminology is invalid_request before network work. Well-formed filters with semantic or hybrid are invalid_request before release/index work, naming both routes: lexical/typeahead to filter by words, or an unfiltered meaning search whose results the caller keeps by membership from get_concept_subsets or expand_value_set. Each page's sourceUri is the actual search request including all parameters, for filtered and unfiltered searches; cursors bind every applied filter. Property/value text is preserved without trimming or case folding. |
| `get_concept_hierarchy` | EVS | A concept's parents, children or paths to the root, bounded. nodes holds the concepts reached, not the one asked about, with unchanged active/status fields and their derived stage where supplied; limit is a page that the cursor continues. Traversal reads minimal records and does not fetch properties, so a property-only deprecated mark does not affect its stage. Its stage may differ from a detailed concept read that requests the property. pathsToRoot returns each path the platform gives in paths, the codes from the concept to the root in the platform's order, with each concept on them once in nodes; depth, limit and cursor do not apply to it. An empty nodes can mean that the concept asked about is retired, which the answer does not show; resolve_retired_code does. For parent/child, deadline exhaustion preserves verified partial content without nextCursor; the first actual bound stays, otherwise truncation.bound is deadline with limit/reached in milliseconds. Ask for less depth or retry. Before any verified start, or for pathsToRoot, deadline exhaustion is upstream_unavailable, never partial paths. |
| `expand_value_set` | EVS | The members of a value set, paged and bounded by the tool itself. It pages by count and offset, as FHIR $expand does, in place of a cursor (the exception to M6.1); activeOnly is false unless given. |
| `get_concept_neighborhood` | EVS | Bounded traversal across roles and associations with a budget per kind; nodes holds the concept asked about at depth 0 and those reached, with unchanged active/status fields and derived stage where supplied; maxNodes counts them all. The traversal does not fetch properties, so its stage may differ from a detailed concept read when that property is the only marker. edges holds an assertion once, as first reached, though the platform lists it at both concepts. Given, budgetPerKind bounds the nodes each kind adds; not given, the tool shares maxNodes among the kinds asked so that none present is starved, in a way of its own. Negative assertions are returned marked, with the nodes they reach, which are not followed further unless includeNegative. Deadline exhaustion preserves the verified partial graph with per-kind truncation and the first actual bound; otherwise truncation.bound is deadline with limit/reached in milliseconds. Ask for less depth or fewer kinds, or retry; before any verified start, it is upstream_unavailable. |
| `get_concept_subsets` | EVS | The subsets a concept belongs to. |
| `get_concept_mappings` | EVS | The maps the platform carries on a concept, from it to other terminologies, unchanged and each with its target's version where the platform gives one; maps into the terminology from others are not this tool's. targetTerminology keeps the maps whose target the platform names exactly so, case included. |
| `resolve_retired_code` | EVS | Whether a code is retired (active false, as the platform publishes it), its status, and what the platform names as replacing it: replacements is an empty list, present, where the platform names none, retired or not. This replacement summary omits derived stage; use a full concept read for the complete record. |
| `list_relationships` | EVS | The relationship catalogue of a release, polarity marked by code. |
| `list_terminologies` | EVS | The terminologies available, with their current releases. |
| `list_mapsets` | EVS | The whole current EVS mapset catalogue, with mapset versions verbatim and no NCIt release. |
| `list_mapset_entries` | EVS | One unfiltered page in EVS order. Each entry preserves its EVS fields and requires provenance without a release. If an EVS entry has its own provenance field, the server's provenance occupies the outer key and the EVS field stays unchanged in provenance.upstream.entry.provenance. A continuation binds the mapset code, applied limit and observed mapset version. No NCIt release is selected or returned. A bound that prevents verifying the whole page is a structured error, not partial success. `list_mapset_entries` refuses an empty, `.` or `..` catalogue code as `invalid_request` on `mapsetCode` before any EVS request. |
| `resolve_registry_release` | caDSR | The caDSR export's generation date and distribution, with published false and no registry release identifier. |
| `get_data_element` | caDSR | One data element, with the sections include selects; without include, the record's own fields. For publicId, use the requested version or the latest. For questionText, only versions returned by the preferred-question lookup qualify. Use the requested version or the latest match, with an invalid request naming the candidates when several public IDs qualify and not_found when none does. longName is capability_unavailable until the platform serves that lookup (OP-C02). Item versions compare by exact numeric value (4 equals 4.0); request spelling and the upstream version string in content and provenance are preserved. Latest means highest version regardless of workflow or registration status, including retired and draft. valueDomain preserves raw type and referenceTerminology; URI values stay unchanged. Request valueDomain alongside permissibleValues: an empty value list alone does not distinguish non-enumerated from empty enumerated domains. A list the platform leaves out is an empty list. |
| `match_data_elements` | caDSR | caDSR has deprecated the CDE Match operation used for data-element matching; no replacement is available. These calls continue while caDSR serves the operation. Withdrawal is reported as upstream_unavailable. Use these results as candidates for curator review, not as approved mappings. The server passes workflowStatus and registrationStatus (a free string, for example Standard, Superceded or Superseded) unchanged as CDE Match headers and does not compare returned statuses with those filters. filters.context names one context: a comma, which caDSR reads as a separator, is invalid_request before any upstream call. Data elements matched to described entities are scored and rule-attributed, at most matchLimit for each entity; the contract's default is 10, and the maximum of 100 is this specification's, the contract stating none. A warning names each entity for which caDSR announced another number of matches than it sent, unless matchLimit explains it; announced matches without any row are upstream_unavailable. The classificationScheme filter takes both publicId and version. modelVariant and similarityThreshold, which the platform does not take, are an invalid request when given. At most 10 entities a call: the contract states no maximum, and one entity took 28.9 s (10 September 2026) against a match timeout of 45 s. Requires a caDSR credential accepted by the configured endpoint; the staging endpoint also needs the NIH VPN. Each entity may supply at most 10 permissible values. An oversized nested list is invalid_request naming entities.permissibleValues before any upstream call, never silently truncated; omitted and empty lists retain their meaning. |
| `match_value_meanings` | caDSR | Use these results as candidates for curator review, not as approved mappings. Value meanings and concepts matched to values, each naming its exact input `value` and matching rule, with its crosswalk and with the matched item's definition where vmMatch gives one; strictness is vmMatch's matchType, terminologyScope its evsTerminologyCodes. At most 10 values a call: the contract states no maximum, and one value took 15.5 s (10 September 2026) against a match timeout of 45 s. A warning names each value for which caDSR announced another number of matches than it sent; announced matches without any row are upstream_unavailable. |
| `get_form` | caDSR | A form or case report form by public id, with its definition, type, dates, instructions and classification schemes as the platform gives them, and its modules and questions; a keyword is an invalid request saying the platform needs an identifier (Form/query takes a public or protocol id only). Item versions compare by exact numeric value (1 equals 1.0); request spelling and the upstream version string in content and provenance are preserved. |
| `get_permissible_value` | caDSR | A permissible value by the identifier caDSR REST publishes for it; capability_unavailable until the platform retrieves a value by it (OP-C10). |
| `get_code_map` | caDSR | Code maps between source code systems and registered value sets, one per data element of the CRDC crosswalk with the contexts and commons that use it; targetContext selects those a context or commons uses, dataElementId one data element. |
| `list_contexts` | caDSR | The registry's contexts, by name. Requires a caDSR credential accepted by the configured endpoint; the staging endpoint also needs the NIH VPN. |
| `list_classification_schemes` | caDSR | Classification schemes as objects with their nested items; capability_unavailable until the platform lists them (OP-C13). A data element's schemes come with get_data_element. |
| `find_data_elements_for_concept` | Cross-domain | The data elements that use a concept, as an object class, property or permissible value concept, optionally across its descendants; with includePermissibleValues, also the permissible values whose value meaning stands for it (the reverse lookup, OP-S04). Graph associations identify public IDs only, never CDE versions or value-to-version assignments, because Shared SI merges versions. caDSR API item versions remain unchanged. dataElement.longName is present unchanged only when the public ID has exactly one distinct graph label; otherwise it is absent. A unique label makes no current-version claim. For a version's name, call get_data_element with an explicit version. Each use names all graph roles and actual matching concept codes, with optional integer displayOrder; the graph gives no primary flag, so use get_data_element for caDSR's primary indicator. Representation-term use is not covered by this route, so absence does not establish non-use. An explicit release must match the Shared SI NCIt graph version even without expansion: release_mismatch on a difference, release_not_available for an absent version, before graph content rows are read. Without release or expansion, provenance.release reports only the graph's supplied NCIt version/date, or is absent when its version is absent; EVS is not resolved and its implicit session pin is neither used as the graph release nor changed (X-22). Both actual graph identities and dates remain present. Expansion retains EVS call/session selection and graph alignment. Descendant expansion first counts the distinct closure concepts, including the start; more than 1,000 is bound_exceeded with bound closure_concepts, limit and reached, before any data-element join. No caller parameter changes that work bound. |
| `get_concept_for_permissible_value` | Cross-domain | The concept a permissible value stands for, named by its data element and value, as the concept record of the release pinned, its provenance naming both content states (release and registry); the caller may name a release or use implicit NCIt resolution (X-22). The data element is read from the caDSR API at version, or the API's latest when omitted; version uses the existing numeric item-version form and comparison, preserving upstream spelling. Only exact NCI_CONCEPT_CODE with a standalone NCIt code resolves through EVS. Otherwise returns unresolved_pv_concept with the exact caDSR code/source and caDSR-only provenance; compound_code, missing_source and non_ncit_source apply in that precedence. Unresolved results make no NCIt concept request but may perform release discovery; release selection and both child permissions remain unchanged. Both successful results include caDSR derivations from the exact-value rows, preserving distinct groups and source order. The EVS concept still represents only the primary; qualifiers are not resolved. Only primaryIndicator Yes identifies the value meaning's primary concept; missing, invalid or conflicting evidence is upstream_unavailable, identical primary assertions of the same code and source presence/value may collapse. Neither array order, display order nor graph main/minor decides. Resolved provenance includes the caDSR read under upstream.cadsr and the pinned EVS origin, with registry state but no Shared SI graphs or graph reads. Secured callers need get_data_element and get_concept child permissions before any reads; expiry after caDSR blocks EVS. The value is compared locally with the API's permissible values by exact, case-sensitive equality (no trimming, no case-folding), never sent upstream (A7.7); a value it does not have is not_found. By permissibleValueId, capability_unavailable until the platform retrieves a value by it (OP-C10). |
| `resolve_stored_value` | Cross-domain | The literal a data commons stores for a concept of the release given: for GDC through the EVS mapset NCIt_Maps_To_GDC, served unpinned, so the release the mapset reports is compared with the one asked for (release_mismatch on a difference); for the other commons through the CRDC crosswalk, which names the registry state. A CRDC query matches one complete, nonempty ':'-separated component of the upstream conceptCode, never a substring. Each crosswalk value retains its complete conceptCode unchanged, standalone or compound; component membership does not assert equivalence to the compound. confidence is asserted when a published source names the value and none otherwise; evidence names each source consulted ({ mapset, version } or { crosswalk, dataElement }), whether the commons binds values to concepts (valueLevelBinding), and its coverage: the number of stored values found. A commons without a value-level binding (PDC, IDC) returns no stored value with evidence saying so, never the preferred term as if stored. The name of the commons must match exactly, letter case included. |
| `get_release_alignment` | Cross-domain | The release of every dataset a cross-domain answer rests on (NCIt, the Shared SI NCIt and caDSR graphs, the caDSR export), each date ISO-8601; intervalDays, the largest interval in days between any two of their dates; and a warning naming maxIntervalDays when intervalDays exceeds it. |
| `ground_value` | Workflow | Use these results as candidates for curator review, not as approved mappings. For a concept: the data elements that use it, the permissible values that stand for it, and, with commons, the stored values a commons uses for it, each asked by the concept, under a graph provenance envelope naming the actual graph states and registry. The concept keeps normal EVS release selection. Graph hops and result-level provenance report only the graph's supplied NCIt version/date, or omit release when its version is absent, independently of an implicit EVS pin (X-22). An explicit release must also match the graph version: release_mismatch on a difference, release_not_available when absent, before graph content rows are read. Both actual graph identities remain required. dataElement.longName is present unchanged only when the public ID has exactly one distinct graph label; otherwise it is absent. A unique label makes no current-version claim. For a version's name, call get_data_element with an explicit version. Data element uses name all graph roles and actual matching concept codes, with optional integer displayOrder; the graph gives no primary flag, so use get_data_element for caDSR's primary indicator. Representation-term use is not covered by this route, so absence does not establish non-use. Without commons there is no storedValues. Its name must match exactly, letter case included; another spelling gives an empty storedValues. A text is resolved as search_concepts resolves it with its defaults (lexical, limit 10), to its first result, the concept chosen named in the result. The caDSR registry is unpinned (X-21). A hop holds at most find_data_elements_for_concept's maximum (1,000), its bound `results`; each hop's truncation is carried (perHop), and since each hop is asked by the concept, one hop's bound limits no other. |
| `expand_cohort` | Workflow | The codes a cohort query should use: the concept itself and its descendants to maxDepth. active and status are those of the concept asked about, as the node record carries them, so a retired concept shows as one. stage is derived from that minimal node read; it does not fetch properties and can differ from a detailed concept read that requests properties or semantic type. A code an exclusion role of the concept asked about asserts is withheld from codes and listed in excluded with its assertion, unless includeNegative keeps it in codes (still listed), one excluded record per exclusion assertion. Only that code is withheld: its own descendants stay in codes when they are also descendants of the concept asked about. A descendant's own exclusion roles are its own, not the cohort's. maxNodes counts the codes, the concept included. The result equals composing get_concept_hierarchy (child, depth maxDepth) and get_concept_neighborhood (depth 1). |
| `harmonize_data_dictionary` | Workflow | caDSR has deprecated the CDE Match operation used for data-element matching; no replacement is available. These calls continue while caDSR serves the operation. Withdrawal is reported as upstream_unavailable. Use these results as candidates for curator review, not as approved mappings. Matches a data dictionary's columns to data elements using each column's name as the entity and description as entityUserTip. Within one tool call the server reuses one CDE match for identical column names and descriptions and retains each column's result. Each column's sample values are aligned to value meanings (vmMatch); unmatched names the columns without a match. Match provenance names caDSR, not a registry release or a common snapshot across calls. The server passes workflowStatus and registrationStatus unchanged as CDE Match headers and does not compare returned statuses with those filters. filters.context names one context: a comma, which caDSR reads as a separator, is invalid_request before any upstream call. Each column may supply at most 10 sample values. An oversized nested list is invalid_request naming columns.sampleValues before any upstream call, never silently truncated; omitted and empty lists retain their meaning. Its CDE matching calls require a caDSR credential accepted by the configured endpoint; the staging endpoint also needs the NIH VPN. |
<!-- tool-summaries:end -->

[docs/specification.md](docs/specification.md#2-tools) gives each tool's inputs, bounds, defaults and
result records. The description a client receives with each tool says what the tool is for, what its arguments mean,
what comes back and how it fails, and names the requirement (OP-*, C-*) of every capability the
platform lacks. The server instructions carry what spans tools: the error record, the release rule and
a map from each decision to the tool that serves it.
The caDSR tools are available in `cadsr` and `unified`, the cross-domain and workflow tools in
`unified`. CDE Match and the lists-of-values API have contract-crafted fixtures. For live caDSR
reads, see the [21 December 2026 production access observation (#1380)](https://github.com/CBIIT/nci-sip-mcp/issues/1380).
Runtime responses always come from the configured upstream, never from a built-in fixture.

GDC stored values use exact release-pinned concept maps after a separate
`NCIt_Maps_To_GDC` identity read. The map-set's unpinned release must match the requested
release. Each stored value's `provenance.upstream` now carries `map` and
`mapset: {sourceUri, record}`, not a raw term-search row or map-set record. Compact `map`
rows preserve upstream fields without adding omitted `mapsetCode` or
`sourceTerminologyVersion`; clients needing the verified map-set identity and release read
the stored value's `source.mapset` and `source.version`. A row that names another map set is
`upstream_unavailable`. Direct
`resolve_stored_value` refuses more than 1,000 GDC rows with `bound_exceeded`;
`ground_value` instead reports a cut stored-value hop in `perHop` and delivers the other hops.
Other mapping targets do not count against the GDC bound.

Data elements include their definition, short name, latest-version indicator, begin/end dates
and origin. Null means that the answer producing this record supplied no value; search and
match results do not trigger a detail lookup to fill one. Request `include: [referenceDocuments]`
for all upstream document rows, including question texts, references and templates, unchanged.
The section is absent unless requested.

Each `match_value_meanings` match has required `value`: the exact input string as sent,
identified by vmMatch's per-input group. Group names and occurrence counts must match
the request; unidentifiable groups fail rather than being paired by position. The same
field identifies sample values in dictionary `permissibleValueAlignment` records.

`match_value_meanings` accepts an omitted upstream `matches` list only when that group has
`numberOfMatches: "0"` (the string) and the response has `apiResponse.type: "S"`. The value
contributes no match records; matches for other values remain in platform order. An
all-unmatched call returns `matches: []` with the usual provenance. Every other omission and
every present malformed list remains `upstream_unavailable`, never a partial success.

An answer that its source shows to be incomplete is `upstream_unavailable` too, never an empty or
shorter result: HTTP 202 or 206 (a GET is sent once more first), and caDSR matches that are announced
without any row, where the message names the announced number.

If caDSR announces another number of matches than it sends, the matching tools and
`harmonize_data_dictionary` return the rows with a `warning`. It names the input by position and both
numbers, for example `entities[0]: 50 announced, 25 received`. Fewer rows get no warning when
`matchLimit` explains them. With a warning, the number and the rows disagree, so the list cannot be
confirmed as complete. What caDSR counts is an [open question](docs/upstream/cadsr.md#cadsr-match-count).

### Select result sections and pages

Search first, then read the chosen record: `search_concepts` returns concept summaries
without definition/synonym sections; pass a hit's code to `get_concept` for those details.
For data elements, use `get_data_element` with a preferred `questionText` or
`find_data_elements_for_concept` with a known NCIt concept.
`include` on `get_concept`, `get_concepts` and `get_data_element` selects optional sections,
not a replacement for required fields or provenance. For CDE permissible values, also request
`valueDomain`: an empty value list alone cannot distinguish a non-enumerated domain from an
empty enumerated one. Use `get_form` with `includeModules: false` when form metadata suffices;
modules and questions are then absent. Omitting that argument retains its documented default.

Illustrative first-page/detail arguments follow; use the identifiers and discovered release
appropriate to your task. These are argument examples, not captured results or size measurements.

| Need | Tool | Arguments |
| --- | --- | --- |
| Concept definition | `get_concept` | `{"terminology":"ncit","release":"26.09d","code":"C4817","include":["definitions"]}` |
| CDE values and domain | `get_data_element` | `{"publicId":"123","include":["permissibleValues","valueDomain"]}` |
| Form metadata only | `get_form` | `{"publicId":"123","includeModules":false}` |
| Concept search page | `search_concepts` | `{"terminology":"ncit","release":"26.09d","query":"kinase","limit":5}` |
| CDEs and permissible values linked to a concept | `find_data_elements_for_concept` | `{"conceptCode":"C17357","includePermissibleValues":true}` |
| Code-map page | `get_code_map` | `{"limit":5}` |
| Mapset entry page | `list_mapset_entries` | `{"mapsetCode":"NCIt_to_ChEBI_Mapping","limit":5}` |
| Subset member page | `expand_value_set` | `{"terminology":"ncit","release":"26.09d","code":"C54443","count":5,"offset":0}` |

For tools with `limit` and `cursor`, request the page size you need and pass a returned
`nextCursor` unchanged as `cursor` to continue. Preserve the original query, options and
effective terminology release, where applicable; changing them is not continuation. For omitted EVS releases,
use the effective release in the first result's provenance to keep sessionless calls stable
([release rules](#mcp-tools)). `get_concept_hierarchy` uses these controls for parent/child
pages; `pathsToRoot` does not use depth, limit or cursor. `expand_value_set` instead uses
`count` and `offset`: continue by the number of members returned, with the same selection,
until the returned `total` is reached. It has no cursor. `list_relationships` has no caller
size or section selector. For exact unpinned graph continuations, leave `release` omitted:
their cursors bind the original arguments and the graph/content snapshot, not an EVS pin.

caDSR list cursors (`list_contexts` and CRDC `get_code_map`) also bind
the ordered identities of the complete applied list. A reordered, lengthened, shortened
or identity-changed list is `invalid_request`: restart that tool without `cursor`.
Pre-fingerprint caDSR list cursors require the same one-time restart. Item text may change
without changing identity or order; the next page serves current text with its own provenance,
not a full-content snapshot. Context names are their identities; code-map identities are
public IDs and numeric item versions. Returned version spellings stay unchanged.

Paging and truncation are different: `search_concepts` has no `truncation` field, and
an absent cursor does not prove a graph is complete. Read any applicable
[truncation record](#provenance-and-truncation), including per-kind cuts, and
[graph bounds](#graph-bounds) before treating a partial answer as exhaustive. Selection does
not alter [errors](#errors), release checks or provenance; an error is never an empty page.

### CLI

The caDSR, cross-domain and workflow tools, `resolve-release` and `list-terminologies` have a
subcommand of the same name with dashes; the ones below show the shape of a call. The other EVS
content tools (concept, hierarchy, neighborhood, subsets, mappings, value sets, relationships,
retired codes) are MCP-only.
`search`, `lookup` and `traverse` are the local-index CLI commands beside `release-info`; the
index lifecycle commands (`index-sample`, `index-build`, `index-rebuild`, `index-builds`,
`index-activate`) and `evaluate` are described under [Build a small local
index](#build-a-small-local-index).

- `resolve-release ncit --channel monthly`; `list-terminologies`
- `get-data-element --public-id 2200604`; `get-data-element --question-text 'Sex of a Person'`
- `list-contexts`; `list-classification-schemes`; `resolve-registry-release`
- `get-form --public-id 5406471 --no-modules`; `get-permissible-value 9192925`
- `get-code-map --target-context GDC`
- `match-data-elements '{"name":"Patient Gender"}'` (`--filters` takes a JSON object);
  `match-value-meanings Male Female --strictness unrestricted` (repeat `--terminology-scope` for
  several codes)
- `find-data-elements-for-concept C17357 --include-permissible-values`;
  `get-concept-for-permissible-value --data-element-id 2200604 --value Male --version 4.0`;
  `resolve-stored-value C4817 GDC`; `get-release-alignment --max-interval-days 31`
- `ground-value --concept-code C4817 --commons GDC`; `expand-cohort C4817 --max-depth 2`;
  `harmonize-data-dictionary '{"name":"Patient Gender","sampleValues":["Male"]}'`

### Graph bounds

The walk proceeds one depth at a time from the seed, so nearer nodes
claim the limits first. The result's `truncation` is `{"occurred": false}`, or
says which bound dropped something and how much (see Provenance and truncation).
Hierarchy excludes the seed from its page limit and has no edge cap; neighborhood
counts the seed against its global node limit. Within each depth, relationship kinds
take turns across the whole frontier; each kind spends its allowance only on
new nodes. Edges to existing nodes do not spend that allowance. Mixed-kind walks
report `perKind` truncation records when anything is dropped.

Each traversal can make at most 200 HTTP attempts, including retries, split batches and status hydration.
Hierarchy paging replays the pinned walk within those 200 attempts (roughly 9,900 nodes for an
ordinary depth-one fanout at 50 per batch, fewer with retries or oversized responses);
exhausting the request budget returns
`bound_exceeded` and asks the caller to narrow the query. `list_relationships` shares the same 200
attempts across its two catalogues, and the workflow tools share one outbound request budget,
retries included. Neighborhood and CLI traversal
return `bound_exceeded` before any graph is available; otherwise the partial graph reports
the first bound that dropped anything, using `requests` if no earlier bound was reached. Unread kinds carry
their own truncation record with `omitted: 0` and `exact: false` when the omitted
relation count is unknown. An explicit kind allowance uses `kind_budget`
truncation. These budgets are independent for concurrent calls.
The shared 50 s default call deadline also stops traversal work. Except on API wait refusals
or overload ([A5.10](docs/specification.md#a5-result-bounding-truncation-and-traversal)),
neighborhood, CLI traversal and parent/child hierarchy preserve verified partial content
on expiry; before any start node is verified it is `upstream_unavailable`. `pathsToRoot` returns
an error, never partial paths. Other upstream failures remain errors.
The first actual bound still wins; the deadline never overwrites it. Otherwise truncation
reports `deadline`, with `limit` and
`reached` in integer milliseconds. Per-kind omissions are lower bounds with `exact: false`
(zero when no positive minimum is known). A deadline-partial result is a successful truncated
answer, with no `nextCursor`, not an error code or a claim of completeness. Ask for less depth
or fewer relationship kinds, or retry.
At `depth`, the walk checks the selected relation lists of the final frontier
within the same request budget. Unseen targets produce a `depth` cut: `omitted`
counts distinct targets one level further, with `exact: false` because further
continuation is unknown. Leaves and cycles to returned nodes are complete.
An earlier bound still wins; oversized final lists report `upstream_cap`.
Once a global node cut is reported, the final check is skipped. Otherwise it
reads only kinds that have no truncation of their own. Status-only reads for
returned nodes may still be needed; they use the same request budget.
Inverse lists are never fetched solely to check continuation. At any nonempty final
frontier, each selected inverse kind without a prior cut reports `depth`, `omitted: 0`,
`exact: false`: an unknown continuation, without claiming a leaf. Forward kinds
beside it are still checked. Descendant checks read final child lists only.

## MCP Resources

- `ncit://concept/{release}/{code}`: the pinned `get_concept` record, with synonyms, definitions, properties and semanticType. The release is required; an upstream failure remains an error.
- `ncit://release/{version}`: a served NCIt version with terminology, channel, version, date, alternatives and provenance. Historical versions use their upstream tags; the configured channel is preferred when both monthly and weekly are present.
- `ncit://index/manifest/{release}`: the active index's manifest only when its release matches. No active index is `capability_unavailable`; another active release is `release_mismatch`. An inactive matching build is not served.
- `cadsr://data-element/{publicId}`: a data element at its latest item version, without extra sections.
- `cadsr://data-element/{publicId}/{version}`: a data element at the named item version; its version is not a registry release.
- `cadsr://registry/release`: export state with source provenance; the listing supplies local time at minute precision without an offset.
- `cadsr://crosswalk/crdc`: the CRDC crosswalk at its 1,000-map maximum page, with item provenance and short public caching. A larger crosswalk reports exact truncation; use `get_code_map` for filters and further pages.

EVS JSON resources appear in `evs` and `unified`; caDSR resources in `cadsr` and `unified`.
Successful reads carry public caching hints on the protocol result. Failed reads are protocol errors;
handler failures carry the shared error envelope. The old `nci-si://` URIs and moving
`current`, `latest` and `active` aliases are removed. Use `resolve_release` to discover a
version, then put that version in the resource URI. CLI `release-info` remains the status report.

## MCP output schemas

Every tool declares an `outputSchema` covering its success object and the shared error
record. In tool and JSON resource answers, a wrong type in a listed server field such as
`provenance.retrievedAt` gives `internal_error`. All other fields, including `provenance.release.date`
and any new server field left off the list, keep `upstream_unavailable`. With several allowed
shapes, a wrong type or omission can name a neighbouring field and use its error code.
Successful `structuredContent` has the same fields
as the JSON text content, which is compact with sorted keys and is the one text form every tool
result takes, errors included; optional fields remain omitted, and there is no extra `result`
wrapper. The schema includes the closed error-code set, provenance and recursive truncation
records. The tool listing stays the same across release channels and upstream availability.

## MCP caching hints

Tool results carry `ttlMs` and `cacheScope` in protocol `_meta`, separate from their JSON
content. Explicitly release-pinned content uses 86,400,000 ms/public; unpinned caDSR content (including
empty results) uses 3,600,000 ms/public. Implicit NCIt calls and computed matching results use 0/private.
Explicit-release cross-domain joins use the shorter 3,600,000 ms/public because the joined caDSR
sources are unpinned; `expand_cohort`, which reads EVS only, keeps 86,400,000 ms/public.
Semantic and hybrid searches use 0, because another index build can replace the active one for the
same release. So does an answer that the call deadline or the request budget cut.
Discovery tools use 0 and `public`; tool errors use 0 and
`private`. The hints describe freshness and sharing; they do not add a server-side cache.

The four list methods and `server/discover` carry 86,400,000 ms and `public` as result
fields. Resource reads carry the same fields on the read result: concept content and
version-addressed EVS release content use 86,400,000 ms and `public`. The index manifest uses 0 and
`public`: another build can replace the active one for the same release.
The unpinned caDSR resources use 3,600,000 ms/public, including registry state: the resource
holds content, while the resolver tool is an uncached status operation.

## Audit records

Every tool call writes one JSON `call_completed` record to stderr, including invalid requests
and failed calls. CLI commands and resource reads use their operation names. Stdout remains
the MCP transport or CLI result. Diagnostic records use the same JSON format.

The completion record includes the correlation identifier, timestamp, tool, safe supplied
parameters, target, requested/resolved releases, status and response code, outbound request
count including retries, result size, elapsed milliseconds and full truncation record. Result
size is the UTF-8 byte length of compact JSON content, excluding MCP framing; no structured
result means null. The result's content is not logged.
When a result withholds error details, the completion record's optional `withheld` list
names only the affected detail keys, including errors embedded in a workflow result.

Parameter audit classes are declared with the tool: identifiers, closed values and limits
may be recorded; free text and unknown parameters are SHA-256 hashed. On protected servers,
tool calls and resource reads hash all argument names and values. A call with more than 32
parameters outside those classes gets one `unclassifiedArguments` entry for them, with a count
and one hash. Hashes let operators
correlate repeated inputs. They do **not** keep short, guessable terminology queries secret.
Credentials and echoed credentials are redacted, even in correlation metadata and upstream
`Retry-After` error details; redaction does not change the actual retry delay. Exception
messages and raw upstream bodies are excluded; external diagnostic messages are hashed.
The diagnostic log level does not disable audit completion records. The platform remains the
authority for audit, quotas and authorisation; this server adds no audit database.
On index storage failure, `index_storage_failed` privately identifies the known `indexFile`,
exception `errorType` and correlation identifier on stderr. That typed file context is not
exception prose: SQLite messages are not logged, and configured credentials in the path are
redacted. The MCP/CLI error record contains neither the database path nor SQLite text;
CLI operators use the stderr diagnostic to locate the file, including startup failures.
If `index-build` runs out of temporary space during download, free space in the temporary
directory or set `TMPDIR` to a larger writable location before retrying.

## Errors

Every failure the service handles is one error record, and the process exit
code of the CLI is 1. The record is the whole result, so it cannot be mistaken
for an empty one:

```json
{
  "error": {
    "code": "invalid_request",
    "message": "Search query must not be blank. Correct the argument and call again.",
    "details": {"parameter": "query", "reason": "Search query must not be blank"},
    "correlationId": "5c1f0c1b8e9a4c3d9d2a6f3b7e1a0c42"
  }
}
```

`details` is present where the failure has data for the caller's next step; the
keys of each code are those of the error record in [the specification](docs/specification.md).
`correlationId` is the `correlationId` in the `_meta` of the `tools/call`
request, or one generated for the call. Authorized resource reads on a protected adapter and
resource admission refusals use a valid supplied `_meta.correlationId` or generate one. Ordinary
reads on public adapters and CLI commands use a generated ID. MCP tool results carrying the record
are also flagged as errors at the protocol level, with the record as their structured content, and
a failed resource read is a protocol error whose message is the record.
Invalid MCP arguments, including wrong types, unknown choices and missing required
fields, use the same error record. The CLI argument parser reports syntax failures
in its own format. An
unexpected exception is a bug and is not converted into a record.

The shared optional `details.withheld` list names declared detail keys whose received value
was not returned. Missing upstream values do not get a marker. For a partly returned list,
the marker names its key while the checkable elements remain available. Withheld values
are neither returned nor logged; the completion audit names keys only.

`release_mismatch.served` preserves elements matching the `release` pattern of the tool
schema. For `upstream_unavailable`, read `details.retryAfter` as follows:

- When the server refuses a start during a pause, it gives its own wait in seconds
  as a string. The server rounds the remaining seconds up to at least `"1"`.
- When reporting a platform response, the server preserves a complete RFC 9110 `Retry-After`
  value unchanged: ASCII digits or an HTTP-date, including its obsolete date forms and leap
  seconds. Outer spaces and tabs are ignored for timing only. Padded values are withheld.

A refused caDSR API, Match, or export redirect returns `upstream_unavailable` and can report
`details.redirectTarget`. The server strips spaces and tabs from the ends of the `Location`
field value and withholds raw non-ASCII targets. A single valid HTTP(S) `Location` is resolved
against the request URL and classified as `same_origin` or `different_origin` by scheme,
normalized host and effective port. After strict percent-decoding, the host must be ASCII
and is compared case-insensitively. IPv6 literals are normalized as addresses. A missing
`Location` leaves the detail absent. An empty, invalid, ambiguous, unsupported, or
userinfo-bearing value, or a target with a non-ASCII decoded host, leaves it absent and lists
`redirectTarget` in `details.withheld`. No redirect is followed or retried, and errors and logs
never carry target text. Other upstream surfaces do not get this detail. The controlled request
transport still reports a policy refusal, not this detail.

Each message ends with the caller's next step. A query that matches nothing is
not an error: it returns its normal shape with an empty list. An answer that
EVS wraps in a success status but that is an error envelope, an error
`OperationOutcome` or an HTML page is `upstream_unavailable`.

| Code | Meaning | `details` |
| --- | --- | --- |
| `invalid_request` | An argument is missing, malformed, out of range, or contradicts another. Text exceeding its field's `maxLength` or the 7,000-byte encoded URL-target ceiling is refused, never shortened: reduce the named field and check filters/pins. A supplied `_meta.correlationId` must fully match `[A-Za-z0-9._:-]{1,128}`: correct it or omit it; refusal uses a fresh safe ID without echoing the rejected value. CLI only: an environment variable is invalid | `parameter`, `reason` |
| `not_found` | The requested release has no concept with that code, or `index-sample` named codes the release does not contain (nothing was indexed); Form-by-ID alone also reads HTTP 200 with `form: null` and `apiResponse.type` E as `not_found`, after the id is validated ([cadsr-forms](docs/upstream/cadsr.md#cadsr-forms)) | `identifiers` |
| `release_not_available` | EVS did not name exactly one latest NCIt release for the channel (`requested` names the requested channel; optional `found` lists versions when several rows were returned), current NCIt tags are malformed (`requested: ncit`), EVS no longer serves the pinned release, or a release resource names an unserved version or one with absent/ambiguous channel metadata | `requested`, `source`, `found` |
| `release_mismatch` | The local index or upstream content names a different release than requested. When served information is unavailable, use `resolve_release` for the current EVS state, independent of the failed response | `requested`, `served` (checkable release elements only), `source` |
| `upstream_unavailable` | The API group is paused; retry after the indicated interval. EVS could not be reached or kept failing after the retries, rejected the request, or returned something unusable: a malformed, HTML or masked-error body, or a 404 from any request other than a single-concept lookup (check `NCI_SIP_EVS_BASE_URL`; for the GDC maps of a concept, check the code with `get_concept`); a caDSR request to the staging origin `https://cadsrapi-stage.cancer.gov` whose host name does not resolve, which adds a suggestion to check the NIH VPN (no other caDSR address or failure gets it); an empty unfiltered terminology listing, with its actual `status` and `attempts`. Call deadline exhaustion uses this code, with `attempts` counting all outbound requests actually started across the call, including retries and release discovery. When retry timing is unavailable, repeat the original call for updated guidance; no wait interval is implied | `surface`, `status`, `attempts`, `retryAfter`, `redirectTarget`, `candidates` (`status` where known, `retryAfter` where verifiable, `redirectTarget` for a classified caDSR redirect; `candidates` for a permissible value whose caDSR rows do not name exactly one primary concept; deadline `surface` where known) |
| `timeout` | Every attempt at an upstream request timed out (`NCI_SIP_TIMEOUT_SECONDS`; `NCI_SIP_MATCH_TIMEOUT_SECONDS` for caDSR matching) before the call deadline; timeouts are errors, never empty results | `surface`, `seconds`, `attempts` |
| `bound_exceeded` | Process admission is full (`tool_starts_per_window` or `concurrent_mcp_calls`); refusals are not queued and make no upstream request, so back off and retry. The start-rate refusal includes a window in milliseconds. A full API group returns `concurrent_api_calls`. Without a prior overload, a rate wait beyond the call budget returns `deadline` (budget and elapsed time in ms). Neither returns a partial graph. Other causes: the next attempt would exceed the shared tool-call ceiling, an EVS response exceeds `NCI_SIP_EVS_MAX_RESPONSE_BYTES`, the local request budget is exhausted before a graph is available, hierarchy page replay exhausts its request budget, or Shared SI descendant closure exceeds 1,000 distinct concepts before a data-element join | `bound`, `limit`, `reached` (for response size, the limit plus one when EVS declared no length), `windowMs` (start-rate refusal only) |
| `capability_unavailable` | The requested terminology or operation is not supported yet, or an index resource has no active index; the MCP tool descriptions name the interim limits | `capability` |
| `cursor_expired` | EVS no longer serves a hierarchy or live-search cursor’s release, or the active indexed-search build changed; restart the query. Same-release build replacement also expires a cursor, with equal release identifiers | `cursorRelease`, `currentRelease` |
| `permission_denied` | Secured caller policy denies the operation, is missing, unavailable or expired; contact the service operator to review access | None; restricted identifiers and required permissions are not disclosed |
| `internal_error` | MCP output validation identifies an unusable server-built field: report the field to the service operator. Other causes: `search` or `evaluate` was called before an index was built, the index was built with other embedding settings than the runtime uses, index storage could not be opened/read/written (safe error text; the private stderr diagnostic names the file), a production evaluation or sample-isolation check refused an operator command, the selected build is unavailable or a concurrent writer changed the active build, (CLI only) the index, the embedding model or the MCP package could not be loaded at startup, or the selected relationship catalogue lacks configured exclusion codes | `missingCodes` for missing exclusions only; absent for other causes |

The CLI `release-info` command succeeds during an EVS outage:
the `evs_api` and `selected_release` fields then hold an error record
next to the local index manifest.

## Caller permissions

The trusted-local default is unchanged. Embedders can inject verified per-request caller policy;
see [caller permissions](docs/caller-permissions.md) for the capability map, denials, session
ownership and private caching. Production identity integration is not yet enabled.
