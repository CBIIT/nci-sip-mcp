# NCI SIP MCP Architecture

Shared SI cross-domain joins and `ground_value` carry a maintenance dependency risk:
the team's [8 October 2026 response](docs/upstream/team-responses-2026-10-08.md) reports
maintenance mode without funding for new API development or maintenance. The project
coordinator owns the [query register](docs/upstream/ssis-dependencies.md).
EVS SPARQL and caDSR APIs are candidate alternatives, not equivalent or implemented fallbacks;
Shared SI failures remain explicit caller errors.

This document describes the implemented Python server: EVS terminology, caDSR metadata,
Shared SI joins and composed workflows served through MCP over stdio or HTTP, with a CLI for
index operations and the original EVS commands.
The diagrams use Mermaid, rendered by GitHub and the
[public documentation build](docs/documentation-site.md). They follow the useful levels of the
[C4 model](https://c4model.com/diagrams), with sequence, lifecycle and data views where needed.

The [wxMCP desk assessment](docs/wxmcp-assessment.md) records version-specific integration
gaps and unexecuted checks; it adds no gateway or runtime dependency. Internal orchestration and
gateway integration are [deferred with research criteria](docs/deferred-capabilities.md).

The [documentation and validation companions](docs/companion-containers.md) are separate
processes and images. The public build contains reviewed documentation only. The local admin
stores original run bundles and renders safe projections; its fixed profiles run committed
source in disposable fixture workers. Its container
has an internal fixture network and its own evidence volume, with a fixed-destination ingress
relay. It has no serving index/model, upstream credentials or Docker socket. See the
[deployment views](docs/deployment.md#local-documentation-and-validation-companion) for data
flows; UAT/PROD administration is disabled ([deployment.md](docs/deployment.md) records where it
may be exposed).

The [Phase 6 architecture decision](docs/decisions/001-si-architecture-alignment.md) maps the
Semantic Infrastructure team's proposal to this implementation and records approved
access contracts. Portable caller enforcement is implemented; production identity integration
remains pending. The [caller-permission flow](docs/caller-permissions.md) shows the opt-in boundary.

| View | Question it answers |
| --- | --- |
| [System context](#system-context) | Who uses the server, and which systems supply its content? |
| [Components](#component-schema) | Where do adapters, business rules and storage live? |
| [Request sequence](#an-indexed-search-call) | How do release selection, retrieval, errors and audit fit together? |
| [Index lifecycle](#index-lifecycle) | When can a build serve requests, and how does rollback work? |
| [Persistence schema](#persistence-schema) | How are concepts, fields and vectors related? |
| [Local and cloud deployment](docs/deployment.md) | Which processes, assets and network boundaries does an operator need? |
| [Operations and authorization evidence](docs/operations.md) | Which signals exist, and which monitoring, retention and control obligations belong to the platform? |
| [HTTP session routing](docs/transport.md#session-routing-sequence) | What happens when a known session reaches another replica? |
| [Release pipeline](docs/container.md#release-pipeline) | How does a tested commit become a verified image? |
| [Validation evidence](docs/evidence-contract.md#evidence-flow) | How are results bound to their original run without inventing completeness or trust? |

## System context

The [content-injection threat model](docs/threat-model.md) maps the upstream, server and
client-host trust boundaries. Source text stays data; fixed furnished prompts tell assistants
not to follow embedded instructions. Structured output does not itself enforce model behavior.

Arrows name requests or supplied assets. Upstream systems own their content; the local index
holds retrieved NCIt snapshots. The acceptance harness can replace the upstreams with local
recorded or contract-crafted fixtures. The protected caDSR scenarios use contract-crafted answers
for offline testing; see the
[fixture guide and dated staging checks](acceptance/fixtures/README.md#request-forms).

```mermaid
---
config:
  theme: neutral
  look: classic
  layout: dagre
  flowchart:
    wrappingWidth: 260
---
flowchart LR
    Consumer["MCP client / application"]
    Operator["Operator / developer"]
    Suite["Acceptance harness"]
    SI["NCI SIP MCP server<br/>EVS · caDSR · cross-domain · workflows"]
    EVS["NCI EVS<br/>REST and FHIR"]
    CADSR["NCI caDSR<br/>APIs and export metadata"]
    SSIS["Shared SI<br/>SPARQL"]
    Assets["Prepared NCIt index<br/>and matching embedding model"]
    Consumer -->|"MCP: stdio or HTTP"| SI
    Operator -->|"CLI: build, evaluate, activate"| SI
    Suite -->|"MCP contract checks"| SI
    Assets -. "operator supplies" .-> SI
    SI -->|"release-pinned content / verified expansion"| EVS
    SI -->|"metadata and matching requests"| CADSR
    SI -->|"graph identity and cross-domain queries"| SSIS
```

## Component schema

```mermaid
---
config:
  theme: neutral
  look: classic
  layout: dagre
  flowchart:
    wrappingWidth: 260
---
flowchart TB
    CLI["CLI"] --> Boundary
    MCP["MCP stdio / HTTP"] --> Boundary
    Boundary["Registry + invocation boundary<br/>validate · select release · bound · audit"]
    Boundary --> Workflows["Composed workflows"]
    Boundary --> Seam["Cross-domain tools"]
    Boundary --> Content["EVS tools"]
    Boundary --> Metadata["caDSR tools"]
    Workflows --> Producers["Shared content producers"]
    Seam --> Producers
    Content --> Producers
    Metadata --> Producers
    Producers --> Clients["EVS / caDSR / Shared SI clients"]
    Producers --> Port["IndexPort: read-only"]
    Port --> Local["LocalIndexAdapter"]
    Local --> Index["terminology-semantic-index: storage + exact scoring"]
    CLI --> Operators["indexing / evaluation operators"]
    Operators --> Index
    Clients --> Http["Bounded HTTP client"]
    Http --> Upstreams["NCI upstreams"]
    Index --> Embeddings["Embedding provider"]
    Index --> SQLite[("SQLite<br/>snapshots · FTS · vectors")]

```

This is a grouped dependency view, not an exhaustive import graph. Shared producers are the
functions in the content modules, not a separate service; workflows and cross-domain tools
compose them. `config.py` and
`context.py` construct the injected collaborators; traversal, relationship catalogues and
evaluation support the operations above. `models.py` and `results.py` define the records.
The registry derives adapter parameters from handler signatures; closed choices live in
`validation.py`. The shared boundary logs one completion record even when an invocation fails.

## Components

| Component | Responsibility | Main dependencies |
| --- | --- | --- |
| `caching.py` | Defines trusted-local producer-selected hints: explicitly release-pinned content and the static server surface (86,400,000 ms/public), unpinned caDSR content (3,600,000/public), resolution/status and the manifest of the active index (0/public), and implicit EVS calls, unpinned exact graph calls, computed matching results or errors (0/private). An index search, or an answer that the deadline or the request budget cut, has 0 and keeps the scope of its class: 0/public with an explicit release, 0/private for an implicit one. Secured calls override these hints to zero/private. It contains no data cache. | `bounds.py`, `models.py`, `permissions.py` |
| `bounds.py` | Owns traversal defaults and maxima, the per-call `Budget` and shared monotonic call deadline. Context-variable scopes share limits across nested work and restore the previous context on exit. The request budget counts 200 HTTP attempts, including retries, release discovery and split batches. The walker rotates kinds across each breadth-first frontier and counts newly admitted nodes against optional per-kind allowances. Neighborhood and CLI traversal preserve partial graphs on request exhaustion; without graph content they raise `RequestBudgetError`, mapped to `bound_exceeded`. Hierarchy page replay always fails with `bound_exceeded` on request exhaustion. Deadline behavior is described below. | Python standard library |
| `cli.py` | Builds command arguments and dispatch from the registry; owns `serve` startup, reports configuration failures and exits 1 on an error record. | `registry.py`, `server.py` |
| `installer.py` | Defines installation plans, local prerequisite checks, guided execution and status, and the local install/configure/verify/start/stop/uninstall actions. Installation recreates only an owned environment, installs the package-shipped hash lock, which includes the index package, and verifies the server's Git identity. | `config.py`, `installer_state.py`, Python standard library |
| `installer_state.py` | Owns the versioned atomic installer state, POSIX exclusive lock, ordered reverification/resume and status projection. | Python standard library |
| `config_snapshot.py` | Opt-in local startup evidence from the actual serving settings; explicit safe-field allowlist, target instance/revision and owned-file cleanup. No live-state or remote discovery claim. | `config.py`, `validation.py` |
| `container_entry.py` | Starts the same server with externally supplied assets, verifies the index and loads the model offline; startup failures name the asset (`settings`, `index`, `model`, `identity`, `context` or `server`) and error class and, for a `PlatformError`, its code and parameter, without library messages. An error after a good start leaves with its traceback. It never builds or activates an index. | `context.py`, `index_adapter.py`, `index_errors.py`, `transport.py` |
| `release_archive.py` | Downloads the stated OWL archive of one named NCIt release from the EVS file server (`archive/<release>_Release/Thesaurus.OWL.zip`, never the latest alias) into a scratch file, checks content type, optional SHA-256, member, size bounds and CRC, refuses a document type, and streams the file into records: the file's own statements, joined with their axiom qualifiers, and `active` false exactly when a status is `Retired_Concept`. It requires one NCIt ontology header/version, exactly one matching NHC0 identifier per class, no separate description for a class, and at most one `owl:deprecated` value per class with the XSD boolean datatype. | `http_client.py`, `errors.py` |
| `transport.py` | Stateful or stateless HTTP over the shared adapter; SDK authentication and scope hooks, Host/Origin admission, body cap, local readiness and token-free auth diagnostics. In stateful mode it binds a session to its tenant and refuses a JSON-RPC id still in use in the session. Sessions belong to one process. | `server.py`, optional MCP/Starlette/Uvicorn |
| `http_listener.py` | Validates the project-specific local HTTP descriptor handover against the configured TCP address and listening state; owns the child's copy and prevents inheritance by descendants. | `config.py`, stdlib sockets |
| `traffic_identity.py` | Local `generate` and `show` commands for an installation identity; captures the raw configured value and installed-version snapshot once, then validates it when rendering the label. `user_agent` renders the server's `User-Agent` (A6.2b), which `Context` hands to every platform client; an unset id gives the product label alone, and `product_user_agent` renders that product-only form whatever is configured. It does not persist the generated value. | Python standard library, `errors.py` |
| `server.py` | Registers profile-selected tools, five resource templates and two concrete resources from the registry on an `mcp` 2.x `MCPServer`, and flags error records as protocol errors. Middleware carries cache decisions from SDK worker threads into tool `_meta` and resource fields, without inspecting content or matching names. Undeclared successful responses fail. The served input and output schemas are the SDK-derived ones without pydantic's generated titles (an output schema is named for its tool), with the nested records described and closed. SDK hints cover lists/discovery. Prompts are packaged in `data/prompts.json`, kept equal to `spec/prompts.yaml` by a test, exposed only by profiles that contain every tool they name, and make no content calls. | `registry.py`, `caching.py`, optional `mcp` package |
| `parameters.py` | What each tool parameter means, in the handler signature (`Described` in `Annotated`): description, stated form and list limits, which `server.py` serves as schema keywords; the nested records' field descriptions. No dependencies. | standard library |
| `permissions.py` | Immutable request authority, capability checks and compound dependencies | `errors.py`, registry, standard-library context variables |
| `server_permissions.py` | Caller-filtered MCP surfaces and session ownership | `permissions.py`, registry, caching, optional MCP package |
| `server_targets.py` | Resolves a typed name or compact dispatch envelope against one profile's MCP tool mapping. | `registry.py` |
| `tool_search.py` | Ranks profile- and policy-filtered MCP targets and returns bounded summaries or an exact SDK schema pair. | `registry.py`, `permissions.py`, `caching.py` |
| `http_auth.py` | Operator-installed authentication integration, verified issuer/identity binding and required-startup validation | `permissions.py`, optional MCP authentication package |
| `registry.py` | Declares each operation once with its handler, output union, optional cache default and adapter exposure. Handlers can select their own cache policy; CLI-only operations do not emit cache hints. Derives input models, CLI arguments and MCP parameters from handler signatures; selects tools by profile and invokes all producers through one boundary. Carries each tool's group metadata and read-only, idempotent, non-destructive, open-world annotations (M1.4). | `handlers.py`, `invocation.py`, `caching.py`, `results.py` |
| `context.py` | Holds injectable settings, clients, read-only index port and embedding provider; constructs the local read adapter by default. Owns concrete model loading and revision checks for provider construction. No operator accessor. | EVS client, `index_port.py`, `index_adapter.py`, package embedding interface |
| `admission.py` | Atomically checks the process's sliding tool-start window and shared tool/resource slots. A dispatcher returns an unclaimed slot; a worker returns a claimed slot on exit. | Python standard library, `errors.py` |
| `api_starts.py` | Shares a running-call limit, rolling start window and timed overload pause across the clients of one API group. | Python standard library, `bounds.py` |
| `audit.py` | Emits one redacted JSON completion record per invocation, classifies parameters from the registry, counts actual HTTP attempts in request-scoped state, and formats diagnostics. Completion records name withheld error-detail keys, including embedded errors, without recording their withheld values. | Correlation context, standard-library logging and SHA-256 |
| `handlers.py` | Validates inputs, orchestrates use cases, pins EVS requests to the configured release channel, enforces index compatibility and implements lookup fallback. Owns tool contracts and pinned resource content; absent and mismatched indexes are explicit errors. | `context.py`, release, traversal, `indexing.py` |
| `catalogue.py` | Reads release-pinned roles and associations once per call, validates row identities and the configured terminology-specific exclusion set, and projects relationship records with polarity by code. Missing exclusions fail the listing and neighborhood call with internal_error and missingCodes; no startup reads or cross-call cache. | EVS client, models, configuration |
| `cursor.py` | Encodes continuation positions with applied arguments, index identity or an ordered caDSR list fingerprint. Validates cursor structure before discovery; release checks bind the independently selected release, and caDSR continuations compare item identities/order after refetching. | standard library, errors |
| `content.py` | Implements the EVS content surface at the effective release, orchestrates search and cursors, and explicitly refuses unsupported Phase 2 options. Reuses fetched graph payloads and batches missing node status reads within the traversal request budget. Indexed search keeps record-local warnings with hits and preserves the source-reported `totalKnown`. | `concept_records.py`, `context.py`, index, traversal, release, validation |
| `concept_records.py` | Projects EVS and indexed concepts with upstream fields, status, sections and per-concept warnings; omits a missing stored retrieval time without substituting one. | `context.py`, `evs.py`, `models.py`, `release.py`, `validation.py` |
| `invocation.py` | Converts expected failures inside the audit correlation context through the single error-code table, preserving declared details and next steps. It words nothing per tool: the raisers own their messages (for example, the matcher's timeout). IndexStorageError uses its safe message and a private typed-file diagnostic, not its exception prose. `error_record` serialises an embedded expected failure without a call_failed warning; storage diagnostics still apply. Unexpected exceptions propagate. | `errors.py`, upstream and domain exceptions |
| `upstream.py` | Parses an upstream response body as JSON content, and classifies a failure that arrived as a success (an HTML page, a webMethods `apiResponse` envelope of type `E` or `A`, a FHIR `OperationOutcome` error, invalid JSON) as `upstream_unavailable` before any caller sees it. | `errors.py` |
| `request_policy.py` | Explicit HTTP policy protocols, constructor-captured scopes and private immutable raw exchanges. Providers own request snapshots and bounded I/O; this interface activates no transport policy by default. | Python `contextvars`, `dataclasses`, `typing`, `validation.py` |
| `http_client.py` | The one HTTP client for upstream platforms: supports JSON GET/POST, form POST and explicitly requested bounded export text; sends the call's correlation identifier, its required User-Agent (A6.2b) and the platform's credentials; refuses every 3xx without following Location or retrying, including same-origin redirects, so no redirect target receives credentials or an unaccounted hop; allows at most one retry of a GET or identified Shared SI SELECT for eligible 5xx, 429, unfinished 202 or 206, or transport failures with jittered backoff and `Retry-After`, but never retries certificate verification failures or Match POSTs; counts only entered attempts against the call's request budget; bounds the response size; classifies the response (through `upstream.py`) before returning it; hands one record per entered attempt to a request-log hook (a hook that raises is logged by type and ignored). | Python `urllib`, `http_response.py`, `request_policy.py`, `upstream.py`, `errors.py` |
| `http_response.py` | Shares a typed response parser between default and controlled upstream HTTP connections. Rejects decimal content lengths the Python interpreter cannot convert. | Python `http.client`, `sys` |
| `evs.py` | Calls EVS REST endpoints through the HTTP client, classifies EVS-specific failures (missing concept, unknown release, unusable content and release mismatch) while shared HTTP failures propagate unchanged, reads the terminology listing (optionally one channel's `latest` row), and normalizes EVS payloads. | `http_client.py`, shared models, NCI EVS API |
| `cadsr.py` | Injectable caDSR client for data elements, forms, context names, matching and registry metadata. JSON contracts govern API shapes. Match POSTs use a separate 45-second transport; only API transports hold Basic auth. Export listing reads are credential-free and parse the exact distribution row without guessing a timezone. | `http_client.py`, `release.py`, `config.py` |
| `cadsr_content.py` | Seven content/registry tools and their resources: validates selectors, projects upstream element/form/map records, pages retrieved lists with argument- and identity-bound cursors, emits per-item provenance and selects the actual cache class. Unsupported capabilities fail explicitly. | `cadsr.py`, `release.py`, `cursor.py`, `caching.py`, `models.py` |
| `cadsr_matching.py` | Two matching tools validate all inputs before calls, translate documented bodies/headers and preserve upstream order, identity, rules and optional fields. Computed results use 0/private. Any entity failure fails the whole call. Rows are counted before the server's own cut; a difference from the announced number that the sent limit does not explain becomes a `warning`, which the audit record repeats. | `cadsr.py`, `cadsr_content.py`, `caching.py`, `validation.py` |
| `workflows.py` | Ground values through independently bounded hops, expand cohorts from child hierarchy and root exclusions, and harmonize dictionary columns. Each harmonization match names caDSR in its provenance, not a registry release or a common snapshot across calls. Each chain shares a request budget, and NCIt workflows select an effective NCIt release; the fine-grained producers supply the content. | `content.py`, `seam.py`, `cadsr_matching.py`, `bounds.py` |
| `ssis.py` | Bounded Shared SI SPARQL client. Fixed templates accept validated identifiers; content queries retain one sentinel row. Both graphs' actual dates and optional versions are returned unchanged. Empty content lists succeed; identity reads require exactly both graphs. Malformed responses and HTTP rejections fail without claiming an unverified cause. | `http_client.py`, `config.py`, `validation.py` |
| `seam.py` | Four cross-domain handlers: graph uses with one combined page/cap, exact API permissible-value primary resolution at a requested or latest item version, literal GDC/CRDC stored values, and four-dataset release alignment. Explicit graph releases and expansion require graph version alignment. Unpinned exact graph reads bypass EVS selection and report only the graph's version/date, omitting release when its version is absent; graph identities and snapshot bind their cursors. Grounding applies this graph rule separately from its normally pinned EVS concept. Never invents registry releases or stored values. | `ssis.py`, `evs.py`, `cadsr_content.py`, `content.py`, `cursor.py` |
| `fhir.py` | Reads and verifies the unpinned NCIt value-set expansion, projects members and applies inactive filtering and local offset paging. | `http_client.py`, release, shared models |
| `release_selection.py` | A lazy invocation scope resolves omitted NCIt releases once, with synchronized first discovery in MCP session state. Explicit releases bypass that state; other terminologies require one. Unpinned exact Shared SI graph reads do not enter EVS selection or use an existing EVS pin as their release (X-22). Session withdrawal fails closed without rediscovery for EVS content. The SDK connection owns HTTP session state; a stdio lifespan owns its stream state. Stateless and CLI calls retain no pin. Audit records the effective EVS release and selection source, including content failures. Implicit EVS calls and unpinned exact graph calls are uncached/private; explicit calls keep their existing public policy only in trusted-local mode. Secured calls remain zero/private. | Release resolver, audit, context variables |
| `release.py` | The release model. `resolve_evs_release` asks EVS for the one row that is latest and tagged with the channel and returns the `ReleaseContext` that one call threads through its requests; zero or several rows are `release_not_available`, with ambiguous versions in `found`. Selection serialization names terminology, version and date; channel is included only when selected through one, absent for an explicit content pin. The pinned path stays internal. `resolve_release` omits it for a terminology without channels. The implicit NCIt pin alone can survive within an MCP session (X-22). `registry_state` reports `published: false`, `generatedAt` and `sourceDistribution`. The export folder supplies local date-time at minute precision, preserved without an offset. Invalid metadata raises `RegistryMetadataError`, mapped to `upstream_unavailable`. | `evs.py`, `errors.py` |
| `index_port.py` | Defines `IndexPort`: active manifest, readiness verification, concept snapshot and paged search only. | MCP records, embedding provider |
| `index_adapter.py` | Implements `LocalIndexAdapter`: validates search, converts package records to MCP records, lets one search at a time into the engine, within the call deadline, supplies the event-to-audit callback and opens the index for serving. Exceptions reach the shared invocation mapping. | `terminology_semantic_index`, models, validation, audit, `bounds.py` |
| `index_errors.py` | Names the package's storage, selection and retrieval errors once for every module that catches or raises them; ingestion errors stay in `indexing.py`. | `terminology_semantic_index` |
| `indexing.py` | Opens the package operator API through a small factory. Feeds the records of a release archive to an inactive package build, projects NCIt build records and evaluates builds for the operator commands. | `release_archive.py`, EVS client, `terminology_semantic_index`, adapter conversion/event helpers |
| `traversal.py` | Resolves which edge types to follow and performs a breadth-first traversal of hierarchy, role, and association relations with deduplication and hard depth/node/edge limits, and gives each node and edge its traversal provenance and the walk its truncation record. | EVS client, shared models |
| `models.py` | Owns serializable MCP concept, index, search-hit and traversal records, plus provenance and truncation. The index adapter converts package records into these views. | `errors.py`, validation |
| `results.py` | Declares the serialized tool records as dependency-free TypedDicts, including optional wire keys and recursive truncation. Registry output declarations combine each success record with the shared error result; the MCP SDK generates their output schemas through a RootModel, preserving the top-level object. | `errors.py`, `validation.py` |
| `config.py` | Loads the profile, the upstream mode and the five upstream base URLs (taken as a set: production defaults in live mode, all required in fixture mode), release channel, exclusion role codes, the two credentials (kept out of every string form), timeouts, EVS retry, batching, logging, data-directory and embedding settings from environment variables and validates them; whether the data directory is usable shows only when the index is opened. | Environment, `validation.py` |
| `validation.py` | Defines the closed value sets (search modes, directions, edge types), the identifier forms of `spec/tools.yaml` (`NCIT_CODE_FORM`, `REGISTRY_ID_FORM`, `ITEM_VERSION_FORM`, `RELEASE_FORM`, `TERMINOLOGY_FORM`), normalizes NCIt codes, and validates search and traversal inputs. | Shared errors, limits in `bounds.py` |
| `errors.py` | Defines validation errors, `PlatformError` with the specification's closed error-code set, correlation and `serialise`. Index exceptions belong to the package and are mapped by `invocation._ERROR_CODES`. | Python standard library |

The scripts share `scripts/processes.py` for ordinary bounded stop/wait operations, SIGTERM
unwinding and log tails. Companion worker shutdown and mutation execution observe the owned
session leader without reaping it, then reap it after group cleanup. The Companion waits for
the leader between TERM and a final KILL sweep. It inspects the group with `ps` only when
`killpg` is denied; ordinary Admin container jobs do not need `ps`. The stock advisory
runner (`scripts/validation/advisory_command.py`) inspects the group during grace after the
leader exits.
Read-only Darwin/Linux snapshots can justify stopping signals, never signalling discovered PIDs
or claiming durable containment. See [Mutation advisory](CONTRIBUTING.md#mutation-advisory)
for budgets and evidence.

## Portable index package

The installed `terminology_semantic_index` package owns the SQLite engine and the evaluation of a
build, and does not import `nci_sip_mcp` or MCP. The server owns what makes the index NCIt's: the
texts of a concept (`indexing.PROFILE`), the score weights (`index_adapter.RANKING`), the evaluation
set, the sentence-transformers provider, validation and result envelopes. NumPy loads for vector and
hybrid search only; the model libraries load only when the concrete provider is constructed.

The server uses these modules of the package. Its
[design](https://github.com/hniedner/terminology-semantic-index/blob/6559a29107f0c8518eb3e8d7aea818cfbde4bbdf/docs/design.md) explains the rest.

| Module in `terminology_semantic_index` | Responsibility |
| --- | --- |
| `engine.py` | `SemanticIndex`: reads, build, sample update, rebuild, activation, build listing and evaluation. |
| `sqlite_store.py` | `SqliteStore`: one file of schema 7 with a write-ahead log. Refuses any other schema. |
| `ingest.py`, `profile.py` | Reconcile pinned pages before any index write; select the texts of a record. |
| `fusion.py`, `store.py` | Score weights, and the filter by an attribute such as the concept status. |
| `catalog.py`, `results.py` | Manifests, records, hits and build states, without MCP provenance. |
| `evaluation_sets.py` | Read an evaluation set, which is bound to a release, model, profile and ranking. |
| `embeddings.py`, `errors.py` | Provider interface and hashing provider; exceptions without protocol codes. |

Storage failure flow:
`SQLite/file → IndexStorageError (package context) → invocation.platform_error → MCP/CLI error`;
the same translation sends `typed file → redacted index_storage_failed stderr → operator`.
The public storage error uses a fixed message and the existing next step, with no database
path or SQLite text. Direct package exceptions retain their file/cause context; the file is
also a typed attribute, never parsed from exception prose. The private diagnostic carries
the known `indexFile`, `errorType` and correlation identifier with standard JSON metadata,
not the SQLite message. CLI startup uses the same translation and credential-redaction
scope; the operator learns the file on stderr, not from the public error record.

The server reads and writes the store only through `SemanticIndex`. A missing file means that there
is no index. A damaged or unusable file is an `IndexStorageError`, and one of another schema an
`IndexCompatibilityError`; the server refuses to start with either.
A sample update activates only if the active build is still the one it started from; otherwise the
command fails and the other build stays active.

## Implementation contracts

### Compact MCP dispatch

Startup mode → public catalogue → audit and caller policy → input validation → original
typed SDK callback. In compact mode the catalogue names `search_tools` and `call_tool` only; middleware refuses
direct target calls before SDK dispatch. The same profile lookup resolves the target for
audit, authorization and validation. After wrapper and target checks, validation rewrites the
SDK request context to the typed call. This keeps SDK output validation and returns its
original result, without a second request, slot, audit completion or release scope.

`search_tools` uses the actual published SDK schemas retained during typed registration. It
checks current authority before ranking and never probes or changes a release pin. Its local
producer uses one shared admission slot and a private, zero-TTL cache hint.

### Optional dependencies and SDK state

The core declares one base dependency: `terminology-semantic-index` at an exact PyPI version.
The installed package serves index requests. Ruff confines its imports to four modules:
`context` (embedding providers), `index_adapter` (serving reads), `indexing` (operator commands)
and `index_errors`, from which the other modules take the package's error classes. `create_mcp()` loads MCP on demand, and the MCP sentence-transformers provider
loads its model library when constructed. Because `cli.py` imports `server.py`,
the latter cannot import MCP at module scope. The package must be installed:
`__version__` reads installed metadata.

MCP is bounded to `>=2.0,<3`; 2.0 renamed `FastMCP` to `MCPServer`. Review migration notes before
lifting the bound. Stateful HTTP release pins and principal binding use the private
`ServerSession._connection` in `server._session_state`; `create_mcp` raises `RuntimeError`
at startup if it disappears. The real-SDK HTTP session test guards this dependency; seek a
public accessor when upgrading. `server._serve_schemas` uses private `mcp._tool_manager` and
`Tool.fn_metadata.output_schema`; a rename raises `AttributeError` at startup, and
`tests/test_server.py` compares the published schemas. `transport.py` places its session guards
inside `session_manager.asgi_app.app` and uses `coerce_request_id`, `GET_STREAM_KEY`,
`HANDSHAKE_PROTOCOL_VERSIONS` and `principal_components`; `tests/test_http_session_requests.py` guards them with the real SDK.
Governed stateful HTTP wraps that manager's `_admit_session` under the SDK's
`_session_creation_lock`. It counts matching `_session_owners`, including openings, without
duplicating session state. Each server's manager applies the configured cap per principal (default four sessions);
two applications in one process have separate caps. Startup raises `RuntimeError` naming
any missing or incompatible accessor; `tests/test_http_session_cap.py`
guards registration, owner isolation and cleanup against the installed SDK.

Registered MCP callbacks check tool input size and argument-selected permissions before admission;
resource reads reach admission after target authorization and URI resolution. All adapter instances
in one process share the limiter, which checks tool starts and in-flight work together before
`anyio.to_thread.run_sync` dispatches the producer. A claimed slot ends in the worker's `finally`; an unclaimed
slot ends in the dispatcher. Client cancellation cannot return a claimed slot. `anyio` copies
correlation, audit, permission, session release and cache context to the worker; `registry.invoke`
opens deadlines and per-call release selection there. Worker assignments do not flow back.
Mutable cache, audit and session-release carriers carry results back instead. MCP producers
can use at most 32 of AnyIO's 40 default worker tokens (default concurrency 12), leaving
eight for `/ready` and other server work. The first adapter sets both process limits;
another adapter must use the same values and cannot
reset the window or the active count. Index operators and
HTTP readiness do not pass through MCP admission. An authorized read on a protected adapter uses
a valid supplied correlation ID inside the registry audit, including upstream work and the wire
result. Ordinary reads on public adapters ignore supplied IDs. A resource admission refusal uses
its own audit scope. The SDK diagnostic after either scope does not inherit the supplied resource ID.

### One error path

`errors.ErrorCode` closes the codes in `spec/records.yaml`. `PlatformError` carries the code,
a next-step message and only the declared detail keys; `errors.serialise` alone builds its
`{"error": {"code", "message", "details"?, "correlationId"}}` result. The audit boundary opens
`errors.correlated()` once, using request `_meta.correlationId` or generating it; registry
invocation shares that scope. `server.py` exposes errors as `CallToolResult(is_error=True)`
or `ResourceError`.

`invocation._ERROR_CODES` maps expected exceptions through their nearest listed class,
appending the next step and retaining declared details. Raisers own wording:
`cadsr_matching` supplies match-timeout guidance. There is no tool-name branch in invocation.
`invocation.error_record` serializes embedded errors without a `call_failed` warning.
`registry.invoke` takes the adapter's check of the finished answer and runs it inside the audit
scope. `server._check_answer` gives it the published output type, strictly, for tools and resources.
Only fields listed in `validation.SERVER_ANSWER_FIELDS` give `internal_error` in the answer and audit.
An unlisted field, even a new server-built one, keeps `upstream_unavailable`.
For unions, `_wrong_field` takes the first non-missing error or, failing that, the first omission.
Either can name a neighbouring field from another arm and use its code.
The SDK's own plain-text output validation remains behind this check. The CLI has no such check
because the core does not depend on pydantic.
New expected failures use a specific mapped type or a `PlatformError` where data is needed;
unmapped exceptions propagate. Empty results are not errors and errors are never empty data.

Every upstream client parses through `HttpClient` and `upstream.parse_upstream_json`, which refuses
`NaN` and `Infinity`: Python reads them, but they are not JSON.
Default and controlled upstream connections share a typed `HTTPResponse` adapter. It rejects
decimal response lengths that exceed CPython's integer conversion limit before reading the
body, rather than treating them as EOF framing or letting a conversion error escape.
The controlled transport records this as a terminal framing refusal; known truncation can
still retry under its own attempt lease.
Shared `Upstream*` errors reach invocation directly; EVS errors identify only EVS-specific
failures. EVS 404 means "no such concept" only in `get_concept`; other operations use
`_get_existing`, converting it to `EVSResponseError` for a wrong base URL. Unknown-release
`Terminology not found` is `EVSReleaseNotFoundError`, mapped to `release_not_available`.

After the shared opener refuses a caDSR 3xx, `HttpClient` classifies only its `Location`
fields without reading the body. `UpstreamRejectedError` carries the origin class or
the withholding key, never the received target. The controlled exchange path still
refuses 3xx as a policy denial before the server builds that HTTP error.

`http_client._cadsr_redirect_details` reads all `Location` field values and passes only a
singleton to `_redirect_target`. That helper strips SP and HTAB from the field edges and
validates the URI reference before resolving it against the request URL with `urljoin`.
`_http_origin` builds a `(scheme, host, port)` tuple for each URL, taking the parsed port when
present and looking up the scheme's default otherwise. `_normalized_http_host` strictly
percent-decodes registered host names and validates their ASCII syntax before folding case.
For IPv6 literals it uses the compressed `IPv6Address` representation. `_redirect_target`
compares the two tuples locally; `_cadsr_redirect_details` discards parsing errors rather than
retaining their text.

The sole Form-by-ID exception is `cadsr._form_absence`: after public-ID validation, only
HTTP 200 with explicit `form: null` and `apiResponse.type: E` means `not_found`.
`acceptance/fixtures/recorded/cadsr/form-unknown.json` supplies no other discriminator, so a
genuine failure in exactly that shape is indistinguishable. No message matching or second
request is permitted; all other shapes, statuses and operations keep common X-15 handling.
The [caDSR requirements package](docs/upstream/cadsr.md) requests an explicit absence signal.

### Release selection

`resolve_evs_release(evs, terminology, channel)` requests
`?terminology=…&latest=true&tag=…` and requires exactly one row, with no fallback channel.
EVS marks latest per channel, so an unfiltered listing can contain two latest NCIt rows.
Only NCIt has channel tags: `current_release` takes any other terminology's sole latest row, and the
result then names no channel. A channel the caller names must still be tagged.
`resolve_release` resolves once per call. Stateful handshake HTTP and stdio reuse the first
implicit NCIt pin; explicit calls never change it, and other terminologies require a release.
Sessionless 2026-07-28 HTTP resolves per call regardless of `NCI_SIP_HTTP_SESSIONS`, as do
stateless HTTP and CLI; no process-wide pin exists. A withdrawn session pin fails closed,
asking for a new session or explicit release, without rediscovery. Audit names explicit,
session-held or freshly resolved selection.

`release.pinned_terminology` supplies content paths and `evs.verify_content` checks full
concept identity. When selecting a served EVS listing row by channel or by explicit version,
the selector rejects a supplied pinned segment that does not qualify the requested terminology
with `release_not_available`. Compact descendants attribute the requested release without inventing
upstream version fields. `registry_state` preserves the caDSR export distribution name and its
minute-precision local timestamp without inventing a timezone or registry identifier. Lookup
fallback is limited to `UpstreamUnavailableError` and marked `fallback`; another indexed
release yields `release_mismatch` unless `live_only`. Each index build holds one release and
activation retains its predecessor for rollback.

## Primary flows

### Shared call deadline

`registry.invoke` establishes one request-local monotonic deadline for MCP, CLI and resource
invocations, reused by nested producers and workflow hops and restored on exit. Release
discovery and every upstream client spend the same budget. `NCI_SIP_CALL_DEADLINE_SECONDS`
defaults to 50 seconds, must be finite and positive, and cannot disable the deadline.
Long-running index operator commands are outside this scope through `ToolSpec.deadline`.

Named tool invocations also use the deadline scope's entered-attempt count for the shared
200-attempt ceiling, reusing the traversal constant. `HttpClient._enter` checks the deadline
and the local budget before shared admission, then increments the local counter only if the
attempt is admitted. A local exhaustion keeps its existing traversal result; a refusal by
the shared count returns `bound_exceeded`, never a partial graph. Both count checks happen
before transport.

One serving `Context` holds a server's clients. Each API group shares one `ApiStarts`
lock across those clients. Independent contexts in one process have separate rates and
pauses. At construction and when `create_mcp` accepts a supplied context on any transport,
`Context.require_rates` checks each client's concurrent request cap and pause bounds, even
at defaults. Only groups with a configured rate must share one limiter at that rate.
`HttpClient._api_call` takes a nonblocking permit for the logical request through its
retry or failure. At the defaults, eight permits leave four of the 12 shared slots for other work. Excess
calls get `bound_exceeded` with `concurrent_api_calls` immediately.

`HttpClient._try_enter` checks local bounds and the group under the lock. It charges only
admitted starts. During a pause new calls get `upstream_unavailable` immediately with
`surface` and `retryAfter` (remaining seconds rounded up to at least one). Only the original
request can wait for an eligible retry: up to the minimum pause (default two seconds) within the call deadline or
60 seconds without one. `ApiStarts.overload` calculates the group's capped expiry and
the original request's uncapped retry time from the same monotonic clock reading at
header arrival. A later rate refusal or deadline expiry, including during an
error body read, preserves the first overload status and disclosable advice.

The configured rate is available in full at startup. The pause expiry is also the origin
for recovery: one start per rolling second, doubling each elapsed second up to the rate.
No response is needed. A rate wait ends when a start ages out or the allowance increases,
whichever comes first. Waiting and I/O happen outside the lock. Without a prior overload,
a rate wait beyond the deadline gives `bound_exceeded` with `deadline`, even on expiry
between wake and entry.
With an unset rate a single local user can retry without a rate limit at expiry.

For timing only, trim outer spaces and tabs from `Retry-After`. Before sharing advice, the receiving client excludes
credential echoes in the header or serialized seconds, non-finite seconds and invalid dates.
A leap second counts as the second after `:59`. The configured maximum
(default `MAX_API_PAUSE_SECONDS`) caps each response's
effect on other callers, not the raw advice or the original request's retry eligibility.
`HttpClient._observe_status` emits one `api_pause_capped` warning when safe advice exceeds it.

Every start refreshes its timeout after taking the group lock. Controlled providers read
`TransportStart.timeout_seconds` inside the admitted operation, not the earlier setup
timeout passed to `exchange`. Direct and controlled HTTP start the pause at the headers,
before any body read. `on_start.on_headers` reports the status and first `Retry-After`.
If a controlled body read fails after an overload, `HttpClient._exchange` uses the
captured status, advice and retry time rather than treating it as a new connection failure.
Only providers without that notice start the pause on return of the buffered `Exchange`.
Only 429, 503 and 504 can start or extend a pause. The latest expiry wins, regardless
of request order. No success can shorten a pause. See
[API shares and recovery](QUICKSTART.md#settings) for the operator contract.

Before each actual HTTP attempt, retry wait and traversal work-start checkpoint, remaining
time is checked. Request and match operations use the smaller of their own timeout and the
remaining budget. Success and HTTP error bodies use bounded-progress chunk reads with checks
after each chunk; response-size limits and response closing still apply. A retry wait must fit
in full: never sleep past the deadline or retry earlier than Retry-After permits. DNS resolution
is bounded only by the operating system, and connection setup may take one per-request timeout for
each address of the host name, so this is an elapsed-time budget, not hard real-time; no detached
worker continues after a timeout response.
The connection also checks before each receive, so slowly arriving headers, interim answers, chunk
framing and trailers end with the deadline too. One stalled receive can overrun the deadline by at
most the socket timeout chosen at request open: `min(timeout, remaining)`, where `timeout` is `NCI_SIP_TIMEOUT_SECONDS` or, for matching,
`NCI_SIP_MATCH_TIMEOUT_SECONDS`. Connection-level timeout refresh is deferred: no mid-body stall
has been observed, and HTTP/HTTPS connection subclasses would add TLS-sensitive transport
complexity. Measure recorded EVS/caDSR live timings for stalls before building that refresh.

Deadline exhaustion follows the one error path as `upstream_unavailable`, with correlation,
retry guidance, platform where known and the actual total outbound attempts started across
the call. Ordinary request or match timeout that ends before the deadline remains `timeout`.
Except on API wait refusals or overload
([A5.10](docs/specification.md#a5-result-bounding-truncation-and-traversal)), neighborhood,
CLI traversal and parent/child hierarchy preserve verified partial content on deadline
exhaustion; before any start is verified they return the deadline error.
`pathsToRoot` returns an error, never partial paths. Other upstream failures remain errors.
The first actual bound remains reported; the deadline never overwrites it;
otherwise `deadline` uses integer milliseconds for `limit` and `reached`. Per-kind omissions
are numeric lower bounds with `exact: false`, zero when no positive minimum is known.
Deadline-partial hierarchy has no `nextCursor` and never claims replay is complete. Ask for
less depth or fewer relationship kinds, or retry.

`validation.py`'s `TEXT_LIMITS` supplies per-field Unicode-code-point limits published as
`maxLength` in `inputSchema`; `LIST_LIMITS` supplies separate provisional per-column sample
and per-entity permissible-value counts as `maxItems`. Registry input validation checks all
records before any upstream work; empty and omitted lists are unchanged, never truncated.
`MAX_TEXT_TARGET_BYTES` separately caps the complete encoded
URL path/query at 7,000 bytes, including filters and pins. Excess caller input is
`invalid_request`, never shortened; upstream content is unchanged. The field-specific reasons,
evidence and remeasurement criteria live in `spec/tools.yaml` and the
[QUICKSTART limits table](QUICKSTART.md#limits-and-reasons).

### An indexed search call

This example is `search_concepts` in semantic/hybrid mode for NCIt. The release decision is
shared for the call; a handshake session may already hold an implicit pin. Lexical/typeahead
search instead reads EVS content, and CLI invocations do not retain a session pin.

```mermaid
---
config:
  theme: neutral
  sequence:
    actorMargin: 25
    width: 120
    mirrorActors: false
---
sequenceDiagram
    autonumber
    participant Client as MCP client
    participant Adapter as MCP adapter
    participant Call as Search handler
    participant EVS as EVS release API
    participant Index as IndexPort / local adapter
    participant Audit as JSON audit
    Client->>Adapter: search_concepts<br/>(query, mode, release?)
    Adapter->>Call: Validated arguments<br/>shared call scopes
    alt Explicit release or existing session pin
        Call->>Call: Select release<br/>without discovery
    else First implicit call, or no session
        Call->>EVS: Resolve configured<br/>NCIt channel
        EVS-->>Call: Matching release<br/>or error
        Note over Adapter,Call: Retain a successful implicit<br/>discovery only for a session
    end
    opt Release selection succeeded
        Call->>Index: Verify model + release<br/>embed query + score snapshot
        Index-->>Call: Page, count, provenance<br/>or expected failure
    end
    Call-->>Adapter: Result or error<br/>with correlationId
    Adapter->>Audit: One completion record<br/>without result content
    Adapter-->>Client: MCP result<br/>isError=true on failure
```

Input validation refusals are audited too and do not reach upstream. Unexpected exceptions
are logged by type and propagate; they are never presented as empty success. HTTP admission
and optional authentication precede this tool invocation (see [transport](docs/transport.md)).

### Build a local index

The [operator guide](docs/ncit-semantic-index.md) owns the end-to-end procedure and model rationale;
this section explains the package boundaries and storage flow.

The local index is interim. The [EVS migration guide](docs/index-migration.md) describes the
read contract and future handover; a hosted service, HTTP adapter, switch setting and local
operator retirement are not implemented. Phase 30 changes no caller-visible behavior.
Serving uses `Context.index: IndexPort`; CLI operators open the package directly through
`indexing.py`, including evaluation tooling. Build and evaluation methods never enter the port.

1. `index-sample` enters through the CLI and invokes `handlers.index_codes` through the registry.
2. The handler validates and deduplicates the codes, refuses while the store holds a running or
   finished production build (checked again before the sample is written), resolves the single latest
   NCIt release of the configured channel, then retrieves the concepts from EVS in bounded
   batches, each request pinned to that release. The handler records one retrieval time
   as each batch arrives, before requesting the next. If EVS does not return every
   code, nothing is indexed.
3. The NCIt source adapter turns each EVS concept into a package record: its texts, its status,
   and a payload with the unchanged EVS response and the time it was read. It refuses a payload of
   another terminology or release.
4. Preferred name, synonyms and definitions become separate field rows, deduplicated
   by identical text within each concept. Embeddings are computed in batches of 64
   concepts outside write transactions. Partial builds never serve reads or activate. A lease
   file beside the store distinguishes a running builder from an interrupted one, whose rows
   the next build removes.
5. The developer sample command combines existing same-release concepts and activates
   the new snapshot. `index-build --release` instead downloads the stated OWL archive of that
   release from the EVS file server in one attempt, into a scratch file, and makes no EVS REST
   request. It verifies the archive and that the file declares the requested release, then
   streams each class with its axioms into a file record of its own (`release_archive.py`)
   and builds an inactive snapshot; a duplicate code discards the build. The reader requires a
   single NCIt ontology header and version, exactly one matching NHC0 identifier per class, and no
   separate description for a class. It requires the XSD boolean datatype for `owl:deprecated`,
   preserves its valid boolean forms and refuses duplicate assertions.
   The archive, member and SHA-256 go into the `index-build` result and every concept's provenance
   and payload. The
   shared HTTP client reports local scratch-file exhaustion as an actionable storage error
   before opening the index store.
6. When the active build changes, `index-activate` changes the manifest in one transaction and marks every completed
   build except it and its predecessor `superseded`, which hides them from every read at once.
   The superseded builds
   are deleted after the commit, one transaction each, on every activation (so an interrupted
   removal is retried by the next one). The result's `deletedBuilds` names the completed builds
   that are gone, including those removed on retry, by comparing the store before and after (best effort: commands running at the same
   time can change it, and it is left out with the warning `index_deleted_builds_unknown` when the
   store cannot be read again). `pendingRemoval` lists any not yet gone; a
   storage failure while deleting is logged as the warning `index_build_removal_pending` and
   never undoes the activation. Activating the predecessor is rollback.
   `index-rebuild` embeds stored payloads offline into an inactive snapshot.

### Index lifecycle

These are logical lifecycle stages, not extra database enum values: persisted `state` is
`building`, `complete` or `superseded`; activation and evaluation evidence are separate. The diagram follows
a production build. Developer samples have a separate activation path without the production
evaluation gate and are refused from the moment a production build starts writing to the store.
Downloading alone does not create a build in the store. Failure leaves the
current active build serving.
A failed evaluation leaves its candidate complete and inactive.

```mermaid
---
config:
  theme: neutral
  look: classic
  layout: dagre
---
stateDiagram-v2
    state "Building: short batch writes" as Building
    state "Complete: inactive candidate" as Complete
    state "Passing evaluation bound to this build" as Evaluated
    state "Active: serves indexed reads" as Active
    state "Retained predecessor" as Previous
    state "Superseded: hidden, awaiting removal" as Superseded
    state "Removed" as Removed
    [*] --> Building: reconciled pinned input or offline rebuild
    Building --> Complete: final completion transaction
    Building --> Removed: later build reaps interrupted work after lease check
    Complete --> Evaluated: calibrated evaluation passes
    Evaluated --> Active: explicit index-activate
    Active --> Previous: another build activates
    Previous --> Active: explicit rollback activation
    Previous --> Superseded: another activation no longer retains it
    Complete --> Superseded: an activation does not retain it
    Superseded --> Removed: removed after the activation commits
    Removed --> [*]
```

Activation keeps only the selected build and the former active build. It hides the other
snapshots in the same transaction and deletes them after the commit. Distribution to serving replicas is a separate operator step in the
[deployment view](docs/deployment.md#cloud-one-reference-layout).

### Search

#### Index search

1. The CLI invokes `handlers.search`; MCP semantic/hybrid invokes `content.search_concepts`
   through the same registry. The MCP entry pins the caller's release. Indexed search uses
   the exact NCIt index and requires the optional NumPy `index` extra. EVS-only selectors
   are refused before release/index work, with both word-search and client membership routes.
2. Both callers use `IndexPort.search_page`. `LocalIndexAdapter` validates the search and
   converts records. A first page selects the active build when it obtains the search turn and
   verifies the returned manifest. A cursor continuation remains bound to its cursor's build.
    An unpinned command-line search uses the release active when its turn begins and, after an
    eligible failed first attempt, retries on the index active at retry even if the release changed.
    An MCP search stays pinned to its selected release; an eligible failure retries only on a
    replacement that serves that release, or reports a release mismatch. The package verifies the embedding model and that the build
    was admitted. It counts build rows before a handle first uses them. Each returned concept must
    hold an EVS payload of the manifest's terminology and release. Package events reach audit
    through an injected callback.
3. BM25 scores come from SQLite FTS5 without a candidate cap, over the first 64 words of the
   query. The package splits texts and queries into words itself. Vector search is exact: it
   scans every vector of the build. No vector matrix is cached.
4. Each component is min-max normalized over the fields scored for the query
   and combined as BM25, vector, or a `0.55 * BM25 + 0.45 * vector` hybrid
   score. Scores order the hits of one query; they are not comparable across
   queries. Each concept appears once with its winning field in `matchedOn`; equal
   scores prefer name, synonym, then definition. An exact preferred name, compared
   case-insensitively after Unicode NFC and whitespace collapsing, scores 1 and wins
   ties before other concepts. Code orders remaining ties, including ties at a partition
   boundary. `totalKnown` counts all matches after the index retirement filter, in the same
   snapshot as the page and manifest. The MCP layer preserves returned hits when a concept's
   retirement status and `active` flag disagree, with a warning on that concept; it does not scan
    other matches before returning `totalKnown`. A stored retrieval time must be an ISO-8601
    date-time with a time zone. A missing, blank, nontext, date-only, zone-less or otherwise invalid
    stored time is omitted from an indexed concept's provenance with a warning, never replaced by
    the current time. Live concept results still require `retrievedAt`.
   With that filter,
   scores are scaled over the
   concepts that pass it. Retired-only selection uses the pinned terminology's
   advertised status; an unsupported selection is invalid, never silently unfiltered.
5. Ranked `SearchHit` objects are returned. Each hit's concept carries its provenance
   (`source: evs_index`), and raw EVS payloads are left out unless the CLI's
   `--include-raw` asks for them. MCP returns `nextCursor` until the final page, without
   truncation. Cursors bind applied arguments, the pinned release and, for indexed modes,
   the internal build id. An activation expires indexed cursors even if the release is
   unchanged. EVS cursors expire when their pinned release is withdrawn. The CLI constructs
   its one-page truncation on the MCP side, with an exact count of omitted concepts.
   An empty indexed result carries the index's provenance.

#### EVS search

1. MCP lexical/typeahead validates the scalar selectors before release work. A complete
   property/propertyValue pair permits query omission; subset is one NCIt code or the single
   star. Incomplete pairs, subset alone, lists and partial wildcards are invalid requests.
2. Existing release selection pins the request and cursor checks bind every applied selector.
   Absent selector keys stay absent, preserving older unfiltered cursor arguments. The v1
   encoder writes UTF-8 JSON to avoid expanding Unicode into escapes; the ceiling and legacy
   decoder remain unchanged.
3. Each property-filtered call reads the pinned EVS property catalogue and validates the
   supplied code/name exactly, case-sensitively. Only validated code/name pairs leave the
   client parser; no catalogue is retained across calls. Its HTTP attempt shares budget,
   deadline and audit accounting, and failures follow the existing error path.
4. `evs.search_request` builds the same encoded path/parameters for admission, transport and
   provenance. It maps propertyValue to value, omits term only when query is absent, and
   combines selectors with the existing paging/type/status options. The actual resolved
   request is checked against the encoded-target ceiling again.
5. Before returning a filtered page, including an empty page or continuation, the EVS client
   checks `parameters` against the request: `property`, `subset` and `conceptStatus` each echo
   a singleton list with the exact string sent; `value` echoes the exact string. Unsent filters
   are not checked. A missing, malformed or different echo follows the shared upstream error path.
   A reported `terminology` must name the pinned release on every page, because an empty page has
   no row to verify; EVS may omit it.
6. EVS order, totals and optional lexical highlights are projected without scores. Every hit,
   or an empty page, names the actual search URL, not a concept address. Index provenance
   and other content-tool URIs are unchanged. Shared registry invocation connects this flow
   to the same correlation, fixture/live serving label and cache-hint scopes as index search.

### CLI lookup and the concept resource

1. The handler resolves the current release of the configured channel (monthly by
   default) with `resolve_evs_release`, once for this call. If the index holds a
   different release, lookup fails with `release_mismatch` unless `live_only` is
   set, so that lookups and searches never mix releases. With `live_only` the
   call does not read the index; the CLI still opens it at startup.
2. The concept is requested from live EVS, pinned to that release, and the
   release of the answer is verified. A code the release does not contain is
   `not_found`.
3. If EVS cannot be reached, lookup returns the concept from the index unless
   `live_only` is set. The result then has `provenance.source: evs_index`,
   `servedBy: index` and a `fallback` object with the reason. A channel without exactly one latest release is not an
   outage: lookup fails with `release_not_available` and does not use the cache.

The MCP `get_concept` entry instead calls `content.get_concept`, pins the caller's release,
and requests only the selected sections. It neither consults the index nor falls back to it.
It returns a specification concept record with upstream name, active/status and provenance.

### Traverse

1. For the CLI, direction, the include flags, and `edge_types` select the edge types to
   follow. A combination that selects nothing, or names an edge type the
   direction excludes, is rejected before any request is made.
2. The CLI handler resolves the configured channel once; MCP graph entries instead use
   the caller's release and select kinds from `kinds` or the hierarchy `direction`.
   Both call `traverse_ncit` with one shared `Budget`.
3. The walk is breadth-first, one depth at a time over all start codes, so
   nearer nodes claim the limits before farther ones. Each level is read with
   batched concept requests that include the selected relation lists, pinned to
   the release, and every fetched concept is checked against it. Requested
   depth clamps at 4. Neighborhood allows up to 1,000 nodes including the seed
   and 5,000 edges. Hierarchy allows up to 1,000 returned nodes per page excluding the
   seed and has no edge cap; continuation replays the pinned walk within the request budget and
   holds no more nodes than those requests can read, and no edges to nodes it already has.
   Forward lists at the last frontier are also read, within the same request budget, to distinguish
   a depth cut from a leaf or a cycle to returned nodes. Each batch is processed
   before the next request so the first bound reached keeps precedence.
   A depth cut counts distinct unseen targets one level further, with `exact: false`.
   EVS leaves out an empty list, so a concept read with its children that has none and is marked
   `leaf: false` is `upstream_unavailable`, not a concept without children.
   A reported global node cut skips this check; otherwise it reads only kinds
   with no prior cut. The content adapter still fetches missing node status
   without relation lists before returning public concept records.
   Each selected inverse kind without a prior cut reports depth at any nonempty final frontier with
   `omitted: 0`, `exact: false`; its potentially huge lists are never read solely
   for this check. This explicitly leaves continuation unknown. Descendant checks
   read the final nodes' child lists.
4. `descendant` edges are followed only on request. They come from one EVS
   request per start code, pinned to the release and limited to `max_depth`
   levels, and each is emitted together with the other edges that reach the
   depth of its level. EVS gives a descendant one level, which can be deeper
   than its shortest path.
5. Edges are deduplicated by what they assert: EVS lists a parent link, role or association at
   both of its concepts, and the walk keeps the first arrival. When the same call then reads the
   assertion at its source concept, the edge takes over the group, qualifiers and evidence given
   there and cites that reply. EVS marks a parent link, not the child link, as `defining`, so for a
   hierarchy edge the concept that carries it is the child. Two roles to one target that differ only in group are one edge,
   with the first group; no recorded reply has this form. Every emitted
   edge references emitted nodes, and the
   `Truncation` record names the first bound that dropped anything and counts what it
   dropped (`exact` is false: what lies beyond a dropped item was never read). A concept
   whose relations or descendants exceed the EVS response-size limit is kept as a node and
   counted against the `upstream_cap` bound; the log names it. Its relation lists come in
   one response and its descendants in another: the response that was too
   large contributes no edges, so oversized relations drop every selected
   relation type of that concept, and the other response is still used.
6. Every node and edge carries a `TraversalProvenance`: the release, `evs_rest` and
   `live`, the producing response's time and the walk's correlation identifier, the
   successful pinned EVS request URL (including its query) that supplied the item, its
   `depth`, and for any item but a start code the `relationship`, `direction` and `polarity`
   of the edge that reached it. Polarity is decided by the relationship's code against the
   NCIt exclusion set, never by its name.
7. MCP converts the graph to specification concept and edge records, with edges in assertion
   orientation. Hierarchy excludes the seed and pages in breadth-first platform order.
   Its cursor binds the applied arguments and position; each call replays the pinned walk
   within 200 requests. The page window is not truncation; other bounds still report the
   first real omission. Exhausted replay is bound_exceeded, never a false final page.
   A served historical release continues without discovery. Only its withdrawal triggers
    discovery of the current release and cursor_expired with both release identifiers; that
    replacement lookup does not attribute a discovery channel to the withdrawn explicit pin.
   pathsToRoot preserves every platform path and projects unique reached nodes; depth,
   limit and cursor do not apply to that direction.
8. Neighborhood includes negative targets but expands them only with includeNegative or
   a positive route. Eligibility is separate from visibility, so an earlier negative
   arrival cannot suppress later positive expansion, including after per-kind re-admission.
   Depth follows the eligible route; node provenance retains its first arrival. Root and
   relation provenance cite the successful pinned batch or level-limited descendant URL,
   including its query. A reached node retains that arrival's source URL. Upstream
   relationship codes and names identify edges together, preserving same-named assertions.
   Missing codes remain absent and positive; group, qualifiers, evidence and licence text pass
   through. Legacy CLI name filters leave hierarchy edges intact; their invented names
   are removed.

`EDGE_KINDS` defines each relation list, direction, include flag and hierarchy classification;
`_Walk` owns limits, emitted nodes/edges and their `TraversalProvenance`. Batches are projected
to the keys the walk needs during extraction, bounding frontier memory by node/edge limits
rather than upstream payload sizes. Inverse role/association requests use batches of 10;
response-limit failures halve the batch. All reads share the request budget. The first real
bound keeps precedence; unread start codes report `requests` for every selected kind instead
of an unobserved depth bound. The handler calls `select_edge_types` before release discovery.

## Provenance

`models.py` holds the records that every tool result is built from: `ProvenanceEnvelope`
(the specification's provenance record, field for field, written in camelCase by `to_dict`),
`TraversalProvenance` (adds the traversal record's fields) and `Truncation` (the truncation
record). `live_provenance` builds the envelope of an item read from the configured upstream in
this call, `attribution_of`
carries the licence text upstream sent (none when it sent none; a non-text value is
`upstream_unavailable`; `with_attribution` applies it to a shared record), and `results_cut` is the one
truncation record of a list cut at its limit. `seam.gdc_maps` is the shared GDC reader: one map-set identity check,
then the exact release-pinned concept maps request, filtered to GDC targets. Direct stored-value
resolution refuses more than 1,000 GDC rows; grounding keeps its independent hop truncation.
Each mapping names the exact maps request and the separately read map-set origin; empty
grounding also retains that GDC origin in its joined provenance. No term-search paging remains.
Standalone concept lookup and grounding graph uses, GDC mappings, matching items and traversal
records take `retrievedAt` after their producing response. Separate reads can have different
timestamps; a reused match keeps its original timestamp. An index-served concept with a missing,
blank, nontext, date-only, zone-less or otherwise invalid stored retrieval time omits `retrievedAt`
and carries a warning rather than being assigned a new time. Live concept tools and all other
upstream-derived items require `retrievedAt`.
Standalone lookup cursors exclude
read times from their content identity. Traversal records carry the response URL and timestamp
together; nodes retain both from their first arrival.
Each item is given its envelope where it is built: `NcitConcept.provenance` for a
looked-up or indexed concept, the `_Walk` for traversal nodes and edges, `IndexManifest.to_result`
for the index (the same record in `index-sample` and in the release report), and the handlers for
the release report. The correlation identifier is read from
`errors.call_correlation_id`; the audit boundary supplies one shared by registry invocation, so
that every item and error of a call carries the same. `indexing.index_record` keeps the full EVS
payload in the index. The result form
leaves it out unless the CLI asks.

`registry.invoke` binds `context.settings.upstream_mode` once through
`models.upstream_provenance`, a resettable call-local context variable. The envelope's
`to_dict` selects `servedBy: fixture` for upstream reads in fixture mode and `live` otherwise;
this also covers concept and traversal envelopes without handler parameters. Index and cache
labels are unchanged, as are source, sourceUri, upstream origin, release and retrievedAt.
Lookup's existing cached-copy fallback is NCIt index content and stays `index`, including
when fixture mode populated the index. The server declares response-cache hints but does not
store a separate response cache.

## Audit and diagnostics

`registry.invoke` opens an `audit.audited` scope for CLI and resource calls. MCP opens the
same scope before input validation, and the registry invocation shares it. One completion
record therefore covers successful calls, validation refusals, expected errors and unexpected
exceptions; unexpected exceptions retain their type and propagate. Each call has its own
context-variable state. The HTTP client's per-attempt record increments the audit count before
notifying its optional observer; a request refused by the traversal budget is never counted.

The record carries timestamp, correlationId, tool, supplied parameters, terminology/context
target, requested release and the distinct release references in result provenance, status,
responseCode, outboundRequests, resultSize, truncation and elapsedMs. `resultSize` counts
UTF-8 bytes of compact JSON content, excluding MCP framing; it is null when no structured
result exists. Result content itself is never logged. Full per-kind truncation is preserved.

Every parameter's plain/hash class is declared beside its ToolSpec. Unknown names and values
are hashed. For an MCP correlation refusal, the warning and completion use the same tool
identity: names visible in the profile are literal; other names are hashed. SHA-256 hashes
correlate repeated inputs; they provide no secrecy for guessable public terminology queries.
Configured credentials, their Basic encoding and password are redacted before a record reaches
logging, including accidental echoes in metadata. This takes
precedence if a caller puts a credential in its correlation identifier. Diagnostic exception
messages and raw upstream bodies are excluded; external diagnostic messages are hashed.
All records use strict JSON on stderr; nonfinite input numbers are represented as strings
(`inf`, `-inf`, `nan`) in audit metadata. The diagnostic log-level setting does not suppress completion
records. The platform still owns authoritative audit and authorisation, and the gateway enforces
quotas per verified client. MCP admission protects the process; it does not enforce those quotas.
The audit module adds no persistent store or invented upstream audit headers.

## Persistence schema

The package owns this schema, number 7, in `terminology_index.sqlite3`. The server never reads the
tables itself.

```mermaid
erDiagram
    CATALOG {
        text version "changes with every write"
        text document "JSON: builds, manifests, states, reports"
    }
    BUILDS {
        integer id PK
        text name "build id"
    }
    RECORDS {
        integer id PK
        integer build FK
        text key "NCIt code"
        text source
        text payload "JSON: raw EVS concept, retrievedAt"
    }
    FIELDS {
        text text "name, synonym or definition"
    }
    VECTORS {
        blob vector "float32"
    }
    ATTRIBUTES {
        text value "concept status"
    }
    BUILDS ||--o{ RECORDS : build
    RECORDS ||--o{ FIELDS : record
    RECORDS ||--o| VECTORS : record
    RECORDS ||--o{ ATTRIBUTES : record
```

Every change of the catalog replaces its one row under a new version, so of two concurrent changes
one fails instead of overwriting the other. Each build has its own full-text table, so inactive
builds cannot change the word statistics of the active one. Activation keeps the new active build
and its predecessor; the others are marked `superseded` and removed afterwards. Production
activation requires a passing evaluation bound to the build's release, model, profile and ranking;
samples are exempt and are refused while the store holds a production build being written or already complete.

Earlier server versions keep schema 6 in `nci_si.sqlite3`. This version neither reads nor changes
that file: the index must be [built again](docs/ncit-semantic-index.md#move-from-an-earlier-version).

A cached concept keeps the time at which it was fetched from EVS for indexing.

## Current boundaries

- NCIt is the only indexed terminology. Lexical/typeahead search uses EVS directly;
  semantic/hybrid search requires a matching active index and the optional NumPy extra.
- Traversal is live against EVS rather than cached in SQLite. Inward walks are
  slower than outward ones because the inverse relations of hub concepts are
  megabytes each.
- Exact vector search scans every field on each page. Per-query numeric score arrays grow
  with the field count; vectors are processed in chunks and never cached as a full matrix.
- On 10 December 2026 the caDSR credential then issued for staging only worked over the NIH VPN
  for MCP CDE Match and a direct v1 context-names GET ([#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7598102512)).
  On 28 December 2026 a newly issued credential returned 54 contexts from production through
  `list_contexts`; staging was not reached in that check.
- Data-element keyword search is outside the supported caDSR API. Standalone classification
  scheme listing is unavailable (OP-C13).
- Standalone permissible-value retrieval is unavailable (OP-C10), although REST publishes an id.
  Code maps use the CRDC list alone. caDSR content is cited by item version and retrieval time;
  `resolve_registry_release` reports the export's date separately.
- Form-by-ID alone interprets HTTP 200, explicit form:null and type E as not_found after id
  validation. A genuine failure in the identical shape is indistinguishable; the upstream package
  ([cadsr-forms](docs/upstream/cadsr.md#cadsr-forms)) requests an unambiguous absence signal.
  The operation interpretation raises before the common
  parser, which still classifies every other shape/status/operation unchanged.
- Index builds and activation are operator commands. Production activation requires a
  persisted passing evaluation for that build; [docs/container.md](docs/container.md) is the
  operator runbook.
- The package requires Python 3.14 or newer. The `mcp` package comes with the
  optional `server` extra, which only the `serve` command and the server tests
  need.

## Content and caller contracts

### EVS content identity

Existing concept, batch and descendant client methods require a `ReleaseContext`; there is no
unpinned content default. Full concepts must report the requested version and terminology.
All 33 recorded terminology rows use `{terminology}_{version}` as `terminologyVersion`; a
fixture-backed test pins that construction. Codes without a stated form are encoded as one
path segment. Licence attribution comes only from the content payload that supplied it.

Compact parent, child and descendant entries need not report a version or terminology. Their
provenance names the release addressed by the request, with no invented `upstream` version. An
entry that does name another release or terminology is refused: a later read of the full concept
verifies that concept, not the link to it.

### Public concept batches

`get_concepts` rejects embedded commas before release selection because EVS splits the
decoded list on commas. It makes one nonempty batch request, deduplicating codes on the wire and
reconciling the unordered reply by code. Both output lists retain input order and duplicate
occurrences. Unsolicited or duplicate upstream identities fail closed. Empty input makes no
request; response-size failure returns `bound_exceeded` with `NCI_SIP_EVS_MAX_RESPONSE_BYTES`, never a partial batch.

EVS [limits batches to 1000 codes](https://github.com/NCIEVS/evsrestapi/blob/af1b2794ba944dad5c00e7958eaafb90267f2df0/src/main/java/gov/nih/nci/evs/api/controller/ConceptController.java#L177),
but the deployed URL ceiling is lower. Credential-free IPv4 probes on 5 October 2026, using
repeated C202904 with minimal detail, returned HTTP 200 at encoded request-target lengths
5046 and 7546 bytes, HTTP 400 at 8046, and HTTP 414 at 8296 and 10046.
`bounds.HARD_MAX_BATCH_CODES = 650` and `MAX_BATCH_TARGET_BYTES = 7000` leave 546 bytes
(7.2%) below the largest successful probe. The byte check uses the actual HTTP URL formatter,
including the configured base path, pinned release, escaped codes and include fields. The count
applies before deduplication; either excess is `invalid_request`, without truncation or splitting.

### FHIR value-set expansion

`expand_value_set` accepts exactly one of `valueSet` or `code`, with required terminology
and release. EVS enumerates NCIt subsets only; other terminologies return
`capability_unavailable` after argument validation and without a request. The FHIR client uses
`NCI_SIP_EVS_FHIR_BASE_URL` and shares REST's timeout, retry, licence-key and
`NCI_SIP_EVS_MAX_RESPONSE_BYTES` settings through `HttpClient`.

The recorded platform rejects `system-version`, and its subset enumeration uses latest monthly.
Under A3.2 the client requests the unpinned expansion directly, verifies its identity and exact
`ValueSet.version` before projecting members. Any supplied member code-system version must
also match before filtering or paging. A conflict returns `release_mismatch` without members.
No version normalization, pinned probe, cross-call cache or historical expansion claim is made.
In trusted-local mode, verified results advertise the pinned-content cache hint; mismatches
are private with zero TTL. Secured results always remain zero/private under the
[caller-permission policy](docs/caller-permissions.md).

The complete flat expansion is checked against its reported total before inactive members are
filtered and offset/count applied locally. Nested, incomplete or malformed answers fail closed, as
does an expansion with neither members nor a total; `total: 0` states an empty one.
Count defaults to 200 and clamps to 1000; offset defaults to 0 and activeOnly to false. Paging,
including clamped paging, is not truncation; offset at or beyond total returns an empty page.
Every member carries source-release provenance with the actual FHIR url/version; copyright text
passes through only when supplied. Inactive appears only when true. Oversized responses fail
through the shared byte-cap error, never as partial expansion data.

### Concept subsets and mappings

`get_concept_subsets` and `get_concept_mappings` each read the pinned concept once with
`minimal,associations` or `minimal,maps`. They verify the concept identity and release before
projecting records. Subsets select the exact `Concept_In_Subset` association type, including
computed associations without a relationship code, and take their terminology from the concept.
Maps preserve the specified field values and platform order; extra upstream keys are excluded.
Optional target version and term type are omitted when absent, null or empty. Missing required
fields fail the entire call, even when a target filter would exclude the malformed map.
A row that names its source must name the requested concept, terminology and release
(`evs.verify_maps`, also applied to GDC rows). `get_concept_mappings` leaves out a map into the
concept from another terminology. A row whose `source` is the requested terminology, or whose
target is labelled GDC, is never one, so it is refused when it names another concept. The terminology is read from
`source` and `target`, not from the display labels.
The target filter matches the platform label exactly, including case. Provenance describes
the source concept and its release; the map's target version remains separate. Supplied licence
text passes through, with item attribution taking precedence over the source concept's.
Empty results retain source provenance. `list_mapsets` reads the whole EVS catalogue via OP-E23
without consulting or changing the session pin. Its provenance identifies the catalogue request
and omits the release; mapset versions stay on the rows. `list_mapset_entries` reads the mapset
detail before its unfiltered page. A continuation binds the applied arguments and the verbatim
detail version; a detected version change returns `cursor_expired` before the page read. The
detail and page are unpinned; no NCIt release is selected and no snapshot is claimed.

### Error-detail selection

1. EVS, caDSR, index and HTTP raisers receive an error-relevant value and check its declared
   form before adding it to an error. EVS/index served releases use the tool's release form;
   caDSR has no stated registry-identifier form, so a received mismatch stays withheld.
2. Checkable release elements and complete RFC 9110 Retry-After values remain unchanged.
   The raiser adds `details.withheld` when a received value or list element is not returned;
   absent source fields add no marker. Calendar validation accepts HTTP-date leap seconds
   without converting the error metadata to a delay; retry scheduling is unchanged.
3. `errors.serialise` carries the selected details through the existing single error path.
   `results.ErrorRecord.details` remains a dictionary. `server._serve_schemas` publishes
   the optional withheld-key list with its closed key vocabulary, retaining every other
   detail shape without Python 3.15-only TypedDict syntax or value-dropping validation.
4. `audit._outcome` collects withheld keys from error envelopes, including embedded errors.
   It ignores raw payloads and provenance and adds sorted, unique key names to completion
   records; no withheld values are retained or logged.

### Retired code resolution

`resolve_retired_code` reads the pinned concept once and uses only its boolean `active` to
decide whether to read history. Status remains the upstream value. Inactive concepts use
`/history/{terminology}_{release}/{code}/replacements`; the one-code tool does not need the
batch endpoint or split/retry logic. A history 404 follows `_get_existing` into an error;
a successful empty history or a row naming no replacement yields `replacements: []`.
Replacement codes and names remain unchanged. Their provenance names the history request
and its pinned release, without inventing the version compact rows do not carry. Any
optional upstream terminology/version is validated, and supplied licence text passes through.
HTTP uses the same adapter and registry as stdio. SDK sessions and their implicit NCIt pins
belong to one process: stateful replicas require affinity, while stateless requests resolve
omitted releases per call. [Transport details](docs/transport.md) cover reconnection, health,
readiness and authentication injection.

### caDSR list continuations

1. `list_contexts` and CRDC `get_code_map` validate applied arguments
   and decode a v1 cursor. A continuation without a valid list fingerprint is refused locally
   with `invalid_request` and a restart next step; other cursor families keep their format.
2. Each call refetches its upstream list and projects its current records. Code-map selectors
   determine the complete applied list to be paged.
3. `cursor.list_fingerprint` hashes ordered context names or `(publicId, numeric version)`
   pairs with SHA-256. Numeric spelling differences do not change item identity, and returned
   versions are not rewritten. Text, values and per-call provenance are not hashed.
4. `cadsr_content._page` compares the continuation's fingerprint with that refetched list.
   Changed identity, order or length is a restart error, not an empty or shifted page.
5. The page is sliced only after those checks. Its next cursor carries the same applied-list
   fingerprint, a digest of the applied arguments and next position, keeping accepted long
   selectors within the unchanged token ceiling; its content/provenance come from this call.
   The fingerprint guards continuation consistency, not authenticity or a full-content snapshot.

### Caller authority

`permissions.py` scopes immutable caller authority across registry and nested producer calls.
`server_permissions.py` filters MCP surfaces and protects invocation; `transport.py` applies
HTTP no-store to secured responses. See the [security flow and capability map](docs/caller-permissions.md).

## Recorded EVS observations

These are dated measurements, not current service guarantees. The 1–2 October 2026 checks
used release 26.09d:

- Unknown codes returned HTTP 404 with a JSON message; batch requests silently omitted them
  and had no stable order. Never pair responses by position.
- One machine's IPv6 route failed while IPv4 worked, causing urllib to wait about 120 seconds.
  Diagnose with `curl -4` versus `curl -6` and a scratch IPv4 wrapper before changing code.
- `/descendants` returned every level unless given `maxLevel` (15,808 concepts for C3262).
  Items carried `level` but were ordered by name. The level can exceed the shortest path:
  a depth-2 child walk reached 59 C3262 concepts versus 56 with descendant edges. The recordings
  of C4817 at 26.09d show the same, 29 versus 27: the walk alone reaches C189261 (under C189002, and
  under C159208 one level further down) and C213629 (under C202904, and under C213627). Both
  recordings are right, so neither replaces the other.
- Responses omitted `Content-Length`; oversized bodies were detectable only by bounded reads.
- The terminology listing had 33 rows, including old monthly releases with `latest: false`;
  the current monthly row could carry both monthly and weekly tags.
- A 100-concept batch with all six relation lists took 1.3 seconds and 625 KB for ordinary codes.
