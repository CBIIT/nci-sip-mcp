# Collaborator use-case run and gap analysis, 2 December 2026

```text
1 Retained collaborator package
  ├→ 2 Recorded MCP use-case results → dated observations below
  └→ 3 Collaborator analysis → requested changes below
4 Repository spec/ ← no changes adopted from Stage 3 by this record
```

## 1. Source and limits

At Stage 1, the owner accepted the supplied package without a rerun
([intake](https://github.com/CBIIT/nci-sip-mcp/issues/682#issuecomment-7361318047)).
The original documents, ZIP and intake manifest remain in the project's retained review-evidence
directory `gap-analysis-collaborator-2026-12-02/`; they are not generated CI artifacts.
SHA-256 values below were computed from those original bytes with Python `hashlib.sha256`.

| Original file | SHA-256 |
|---|---|
| `SI MCP Server API Gap Analysis.docx` | `47cda3b028375ed1af40620d4e9affb32de54db2b48392dae888641a5d3f551b` |
| `SI MCP Server API Gap Analysis - Handout.pdf` | `5302dfc70a4a3475710c93b206b8cbfd9296e330e37e1d229db377438a2e8e31` |
| `SI MCP Server Use Cases.docx` | `560862519372b9e00298a5b359d797ccee678b9a0ab760b75c911ca0a074e772` |
| `SI_MCP_Server_API_Gap_Analysis__Evidence_Package.zip` | `905386a63c7eb1f1d4f94f6a0b6987c955d92603e6969a011eb4b6bdffd62e01` |
| ZIP member `SI_MCP_Server_API_Gap_Analysis__Evidence_Package/use-case-run-2026-12-02/use-case-results.json` | `c46423bb71a5dbcb6daee9d28b1667a6243c70fcfc476c9bcaf9b3bf55a94e9e` |

At Stage 1, the intake's credential-pattern scan reports no matches across all ZIP entries;
that scan is not a guarantee against other secret forms or personal/contact information
([intake](https://github.com/CBIIT/nci-sip-mcp/issues/682#issuecomment-7361318047)).
The original response bodies are not republished here.

At Stage 2, the server commit and version are **unknown**. The
[owner's version statement](https://github.com/CBIIT/nci-sip-mcp/issues/682#issuecomment-7361446360)
identifies the 25 November run as `v0.43.0`, but does not identify this run. Neither that
version nor today's server version is assigned to the 2 December evidence.

## 2. Recorded MCP results

At Stage 2, `use-case-results.json` records `live-isolated-stdio`, start
`2026-12-02T06:50:27.821513+00:00`, finish `2026-12-02T06:53:09.165991+00:00`.
Python's `Counter` over its `observations[].status` recomputed these labels:

| Use cases | Observation rows | OK | PAGED | PARTIAL | EMPTY | GAP | GAP_CONFIRMED | ERROR |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 51 | 198 | 139 | 14 | 18 | 3 | 16 | 4 | 4 |

At Stage 2, these are the collaborator runner's labels, not native acceptance-suite outcomes
or a new pass/fail verdict. Grouping rows by use-case ID gives **34** cases without GAP,
GAP_CONFIRMED or ERROR. The supplied report says 35 because it includes `CADSR-06`, which has
a GAP_CONFIRMED refusal. Empty results are not converted into failures.

At Stage 2, a recursive scan of result `sourceUri` fields identifies **84 OK** rows citing
`cadsrapi-stage.cancer.gov`, including these overlapping groups:

| Operation cited | OK observation IDs |
|---|---|
| CDE Match (5) | `CADSR-07.candidates`, `MAP-07.match`, `MAP-07.dictionary`, `BASE-04.program-a`, `BASE-04.program-b` |
| vmMatch (5) | `CADSR-01.meanings`, `MAP-07.dictionary`, `BASE-03.value-meanings`, `BASE-04.program-a`, `BASE-04.program-b` |
| Form API (2) | `CADSR-12.form`, `BASE-01.form` |

At Stage 2, no row cites `NCILovAPI`. The included runner preserves credential environment
variables if present and says credentials are inherited privately (`run_use_cases_ssis.py:431–456,468`).
That code does not establish which variables were present in the actual process. Credential
identity remains unknown. These returned staging results do not verify this project's issued
credential, lists-of-values access, production parity or every matching input. The later
[5 December issued-credential 401](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7432534180)
remains a separate observation; no cause or restored-access claim is inferred from either run.

| Stage 2 ERROR row | Recorded result; scope |
|---|---|
| `CADSR-01.registry` | `upstream_unavailable`, HTTP 404 for `/CDE/XML/` under the runner's unverified staging export base; not proof the production export is absent. |
| `CADSR-01.search` | `upstream_unavailable`, webMethods error envelope for the requested OP-C03 search route; not evidence that the separate Keyword Match API is unavailable. |
| `MAP-02.candidate-meanings` | `upstream_unavailable`, adapter classified the mixed-input vmMatch answer as malformed. The MCP result does not retain the rejected raw body. |
| `MAP-07.unrelated` | `upstream_unavailable`, adapter classified the unrelated-input CDE Match answer as malformed. The MCP result does not retain the rejected raw body. |

## 3. Requested changes, not adopted requirements

At Stage 3, XML extraction of the supplied gap-analysis document's Section 7 tables gives
**44 requests**: 21 caDSR, 14 EVS, 6 joint and 3 Shared SI; 6 P0, 23 P1 and 15 P2.
The IDs and priorities below belong to that report, **not** `spec/requirements.yaml`.
These rows record what the collaborator requested. They do not establish every alleged gap,
approve implementation, or create commitments from the platform teams.

| Report ID | Priority | Requested change |
|---|---|---|
| C-01 | P0 | Honor concept-search status filters; audit documented filters. |
| C-02 | P0 | Distinguish invalid input, absence and failure with consistent HTTP/JSON errors. |
| C-03 | P0 | Remove or document ordinary-read redirects observed in earlier runs. |
| C-04 | P0 | Return schema-valid matching results for mixed, unknown and no-match inputs. |
| C-05 | P1 | Bound matcher latency and input size, or provide asynchronous jobs. |
| C-06 | P1 | Closed by the 10 December [registry-model decision](https://github.com/CBIIT/nci-sip-mcp/issues/361): cite the public ID, version and date modified of each caDSR record, with retrieval time; preserve dated exports separately. |
| C-07 | P1 | Retain existing dated export files. Which files and how often remain open; no new staging location or database snapshot is requested ([#361 amendment](https://github.com/CBIIT/nci-sip-mcp/issues/361#issuecomment-7609102212)). |
| C-08 | P1 | Add paging, totals and truncation signals to list operations. |
| C-09 | P1 | Provide general filtered keyword search, or formally designate Keyword Match. |
| C-10 | P1 | Retrieve permissible values by modern numeric IDs and bridge legacy IDs. |
| C-11 | P1 | Reconcile form query with form-by-ID lookup. |
| C-12 | P1 | Align published contracts, field spellings and JSON data types. |
| C-13 | P1 | Include AI candidate context/status; define scores, thresholds and model identity. |
| C-14 | P1 | Withdrawn for NCIt release identifiers on concept references: caDSR does not record them and the server will not infer them ([#361 amendment](https://github.com/CBIIT/nci-sip-mcp/issues/361#issuecomment-7609102212)). Ask EVS and caDSR for change reporting: an active code can retain its identifier while its meaning changes. [#924](https://github.com/CBIIT/nci-sip-mcp/issues/924) addresses retired or absent references, not this drift. |
| C-15 | P1 | Publish operation-specific access policy matching the contracts. |
| C-16 | P2 | Provide a modern paged classification-scheme catalogue. |
| C-17 | P2 | Provide modern reverse discovery of forms using a CDE. |
| C-18 | P2 | Support modern long-name lookup. |
| C-19 | P2 | Provide changed-since and tombstone feeds. |
| C-20 | P2 | Publish request/size limits and use JSON by default. |
| C-21 | P1 | Include retired CDEs in concept search explicitly; document the default. |
| E-01 | P1 | Serve subset lists and mapsets for every served release. |
| E-02 | P1 | Fix FHIR value-set validation, release selection and duplicate entries. |
| E-03 | P1 | Report missing batch codes and publish batch limits. |
| E-04 | P1 | Apply consistent licensing rules or document route exemptions. |
| E-05 | P1 | Provide release-to-release change reports. |
| E-06 | P1 | Remove internal server identities from errors. |
| E-07 | P2 | Provide meaning-based search or an official index/embedding export. |
| E-08 | P2 | Disambiguate latest releases or label release channels. |
| E-09 | P2 | Reject or identify ignored unknown query parameters. |
| E-10 | P2 | Add hierarchy totals/paging and stable empty-result shapes. |
| E-11 | P2 | Publish release retention and withdrawal schedules. |
| E-12 | P2 | Deduplicate replacement batches and define event semantics. |
| E-13 | P2 | Name target-system versions in mapsets. |
| E-14 | P2 | Bound large filtered FHIR expansions and publish time/rate limits. |
| X-01 | P0 | Name the actual NCIt release and identify caDSR content by its own record versions and `retrievedAt` or supplied graph state. Export date describes the export only; the two sources need no joint release identifier ([#361](https://github.com/CBIIT/nci-sip-mcp/issues/361)). |
| X-02 | P0 | Provide complete, filtered, paged reverse concept discovery, including descendants. |
| X-03 | P1 | Date annotations with terminology versions and concept release presence. |
| X-04 | P1 | Publish caDSR-source-label to EVS-terminology mappings. |
| X-05 | P1 | Identify stored literals, dictionary versions and case rules. |
| X-06 | P2 | Run joint conformance tests for each platform release. |
| S-01 | P1 | Type graph dates and publish an export version. |
| S-02 | P1 | Refresh the caDSR graph regularly, aligned with NCIt. |
| S-03 | P2 | Return machine-readable query refusals rather than HTML. |

At Stage 3, the supplied analyses distinguish platform capabilities not exposed by the MCP
from platform defects, contract gaps and scientific/curation decisions. Their principal
findings concern filter correctness, malformed matching responses, release identity,
completeness and Shared SI freshness. Successful candidate retrieval is not semantic
equivalence or permission to approve a mapping. The report's proposed replacement of Shared SI
with caDSR fan-out is a proposal, not an implemented server route.

At Stage 4, the [source catalogue](catalogue.yaml) and [generated platform requests](README.md)
remain the project's upstream record. This intake neither adds all 44 entries there nor changes
the specification, adapters, acceptance outcomes or scheduled-live-workflow state.
