# Functional status

**Evidence checkpoint: 12 November 2026.** All 1,005 fixture acceptance cases passed on
`52521535f34c28288b3b6615d0bea33548f8af88`, including tests that correctly refuse unsupported
operations. This establishes behavior against recorded and crafted answers, not current access
to every service. The [original report](evidence/acceptance-fixture/2026-11-12.json) and
[provenance](evidence/acceptance-fixture/2026-11-12.yaml) are retained in the repository.

The new anonymous EVS discovery attempt received **403 / text/html** on 12 November and stopped.
The planned in-process MCP concept call was **unexecuted**, blocked by discovery. There was no
new native live-suite run or UAT. The cause and issuing layer of the 403 are unknown.
[First result and independent disposition](https://github.com/CBIIT/nci-sip-mcp/issues/461#issuecomment-6830205261).

**5 December 2026 — manual native live acceptance (#381):** the [single release-discovery/C4817 case](evidence/acceptance-live-manual/2026-12-05.json) passed against EVS NCIt **26.11e** (not fixture pin 26.09d), asserting `servedBy: live`, with **4 logical requests, 4 attempts and 4 transport entries** ([accounting](evidence/acceptance-live-manual/2026-12-05.summary.json), [provenance](evidence/acceptance-live-manual/2026-12-05.yaml)); this is a local manual observation, not scheduled-main evidence or a broader live-suite result.

**Current access policy (not part of the 12 November checkpoint).** No caDSR service is
prohibited; small spot tests are permitted and larger tests are announced to the upstream teams
first, with a request count before any larger automated run. SSIS queries stay bounded, with no
Cartesian products. The [scheduled live suite](../acceptance/README.md) still holds caDSR
cases. This page records evidence and grants no permission; see the
[access guidance](../QUICKSTART.md#upstream-access-and-ssis-transition).

caDSR has deprecated the CDE Match operation used by `match_data_elements` and
`harmonize_data_dictionary`; no replacement is available. Both continue calling it while
caDSR serves it. Withdrawal returns `upstream_unavailable`, without a substitute route.
The [upstream gap](upstream/cadsr.md#cadsr-match-parameters) remains visible alongside the
historical observations and fixture results.

**10 December 2026 — protected staging recheck ([#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7598102512)).**
With the credential then reactivated for staging only and the NIH VPN, MCP `match_data_elements` returned
three matches. MCP `list_contexts` used the legacy route and returned 404; a direct request to
`/v1/getContextNames` also returned 404.
Direct `GET /rad/NCILovAPI/1.0/api/v1/context_names` returned 200 and 54 names.
[The sanitized response](../tests/fixtures/cadsr/staging-context-names-2026-12-10.json)
is replayed through MCP offline. These are spot checks, not a live acceptance run;
  the production transition date is unconfirmed.

## What the evidence covers

**November staging probes.** Direct HTTP rechecks on
[23 November](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7114203427) and
[24 November](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7139797516) returned 401
for protected staging attempts (cause not inferred). On
[25 November 2026](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7176019142), a
collaborator's unified stdio MCP run returned staging CDE Match results for `MAP-07.match`,
`MAP-07.dictionary` and `BASE-04.program-b`. The credential identity is unknown; those
observations do not explain the earlier 401s or establish lists-of-values or AI Engine access.
The unrelated-input CDE Match case still returns a malformed-match error (#639).

On 2 December 2026 a collaborator's MCP run recorded 198 observation rows across 51 use cases:
139 OK, 14 PAGED, 18 PARTIAL, 3 EMPTY, 16 GAP, 4 GAP_CONFIRMED and 4 ERROR
([recomputed counts and limits](upstream/collaborator-2026-12-02.md)). Five OK observations cite
staging CDE Match, five cite vmMatch and two cite Form API; these groups overlap. Server version
and credential identity are unknown, and no lists-of-values call is recorded. These are the
collaborator runner's labels, not native acceptance outcomes or a new acceptance verdict.

| Evidence | Source and time | Result and limits |
|---|---|---|
| Full MCP fixture acceptance | Main CI [43244797057](https://github.com/CBIIT/nci-sip-mcp/actions/runs/43244797057), source `52521535f34c28288b3b6615d0bea33548f8af88`; artifact created 2026-11-12T15:15:43Z | 1,005 passed, 0 failed/skipped, selected = finished = 1,005, no worker crashes or failed/unrun gates. Every node/outcome matches that source's expected file. Artifact creation is not the test start time. |
| Original fixture content | Suite label `ncit_26.09d, recorded 2026-10-26`; individual files retain their own dates, including 2026-10-02 | Recorded and contract-crafted sources stay distinct. These dates are not today's execution date. Original pre-tag suite version `0.37.2.dev1+g5252153` is preserved. |
| Historical scheduled live acceptance | Stored 19 October report, source/date/hash in the generated table below | 46 passed / 0 failed / 920 skipped, a different historical cohort. Unrecorded skip reasons remain unknown; a passed refusal is not content retrieval. |
| Later reported live acceptance | [#381](https://github.com/CBIIT/nci-sip-mcp/issues/381), 27 October, run 40424723816 attempt 2 | Reported 275 passed / 0 failed; 5 registry-release skips, 195 crafted cases, 530 not marked live. This aggregate is not operation-level evidence for the current SHA and does not replace the retained scheduled report. |
| Local driver preflight | Same `52521535…` source, owned synthetic loopback receiver, 12 November | 13 focused controls passed after the separately retained original failures. Real in-process MCP/policy path, two ordered contacts, refusal/response-contract/cleanup controls. Local evidence, not live acceptance. [Independent review](https://github.com/CBIIT/nci-sip-mcp/issues/461#issuecomment-6830013415). |
| New controlled discovery | Production-configured EVS HTTPS route, 12 November, same source | One attempt, 403 / text/html, 118 bytes retained privately; stopped before release selection/content. [Sanitized observation provenance](evidence/functional-status/2026-11-12.yaml). |
| Earlier stage smoke summaries | [2 November investigator manifest](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-6590423102), source `084557569bf0101348f7cd45f2f22ea776d11e87` | Reported 200 for DataElement, Form, LOV, vmMatch and CDE Match; most bodies/headers and full handler results were not retained. These summaries are not independently graded acceptance or proof of protected entitlement. |
| Stage DataElement diagnostic | [11 November direct GET](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-6803408769) | 200 JSON, publicId 2200604/version 4. Direct API evidence only; neither MCP acceptance, stage registry identity nor protected-access verification. |

The fixture report is 239,956 original bytes, SHA-256
`a5f55f31c76ee88ca7e6df071968e12d20b95e45e87d38996debedc5f982f8cf`.
Its provenance also preserves the original ZIP identity. The repository copy remains available
when the CI artifact expires. For each caller scenario and its assertions, use the
[behavioral test stories](behavioural-tests.md); operation forms and historical capture details
remain in the linked request registers. An example owning contract test is not proof that
every wire variant of that operation ran separately.

## Services, environments and destinations

A configured URL identifies where a client would send a request. A dated response establishes
only the particular observed request, not the availability of every operation on that host.
The rows record the contacts of the 12 November checkpoint and earlier; they are
not a report on the current release.
SSIS is the service; production, stage and fixture/local name environments.

| Service / environment | Exact base or operation | Evidence of contact |
|---|---|---|
| EVS REST / production-configured | `https://api-evsrest.nci.nih.gov`; `GET /api/v1/metadata/terminologies?terminology=ncit&latest=true&tag=monthly` | New controlled discovery received 403. The issuing layer is unestablished. Other operation recordings are dated historical evidence, not new contacts. |
| EVS FHIR / production-configured | `https://api-evsrest.nci.nih.gov/fhir/r4`; `/ValueSet/$expand` | Historical recordings only; no new FHIR request. |
| caDSR DataElement, Form, Match and LOV / production-configured | `https://cadsrapi.cancer.gov/rad`; operation paths below | Historical recordings and crafted protected answers; no new production caDSR contact. |
| caDSR export / production-configured | `https://cadsr.nci.nih.gov/ftp/caDSR_Downloads`; `/CDE/XML/` and its export files | Historical export metadata; no new export download. |
| caDSR published contracts / production-configured | `https://cadsrapi.cancer.gov/invoke/pub.swagger:getSwaggerJsonDoc` | Retained contract recordings; reading a contract does not prove operation access. |
| caDSR DataElement / stage | `https://cadsrapi-stage.cancer.gov/rad/NCIAPI/1.0/api/DataElement/2200604` | Exactly one 11 November direct diagnostic succeeded. No registry release/export/refresh identity established. |
| Shared SI REST / production-configured | `https://cadsrapi.cancer.gov`; `/si-api/v1/…` | Historical recorded façade responses; no later request recorded in this checkpoint's evidence. |
| Shared SI SPARQL / production-configured | `https://shared.semantics.cancer.gov/sparql` | Historical recorded queries/refusals; no later request recorded in this checkpoint's evidence. No replacement adopted. |
| CDE AI Engine / stage, investigator-reported | `https://cadsrapi-stage.cancer.gov/rad/cdeai.api.producer.v2:cdeai_rad/getEmbeddingVariants` | The 2 November manifest identifies this request target and 401; body/authentication headers were not retained. Deployment/contract authority remains unresolved; AI matching unexecuted. |
| Fixture / local | Owned loopback fixture origins with dynamic ports; the native report does not retain an exact receiver URL | The 1,005-case suite used fixture/stdio mode. Local driver controls used an independent owned loopback receiver. Neither contacted the services above. |

## Operation-level picture

### EVS terminology and FHIR

The fixture contracts exercise these MCP capabilities, including their failure boundaries.
[EVS request forms](../acceptance/request-forms/evs.md) retain the exact historical paths,
queries, status codes and source files. At the 12 November checkpoint, only the discovery
attempt was newly observed.

| Capability / operation | MCP interface and evidence | Current limitation |
|---|---|---|
| Discover a channel release and list terminologies (OP-E01) | `resolve_release`, `list_terminologies`; `/api/v1/metadata/terminologies`, release-scoped conceptStatuses | Fixture selection and ambiguity/refusal cases pass. New monthly discovery failed 403; no release selected. |
| Read concept details, includes and batches (OP-E05/E07, concept rules) | `get_concept`, `get_concepts`; `/api/v1/concept/{pinned terminology}/{code}` and list form | Identity/status/section/order/missing-code contracts pass in fixtures. Planned C3262 MCP observation was unexecuted; fixture names/statuses are not today's answers. |
| Search or type ahead (OP-E08) | `search_concepts`; pinned `/search` | Lexical paging/filter behavior is fixture-tested. Semantic/hybrid retrieval uses the local index; no equivalent platform embedding-ranked capability has been established. |
| Read relationship catalogues and neighborhoods (OP-E02/E03, concept relation rules) | `list_relationships`, `get_concept_neighborhood`; metadata roles/associations and concept relation paths | Code-based polarity is tested; upstream stable machine-readable polarity remains a gap. No new traversal performed. |
| Read hierarchy (OP-E12/E13) | `get_concept_hierarchy`; `/descendants`, `/pathsToRoot` | Paging/depth/bounds pass on fixtures. Compact descendant rows omit status; the server does not infer it. |
| Read subsets and expand members (OP-E06/E19) | `get_concept_subsets`, `expand_value_set`; `/subset/…`, `/subsetMembers/…` | Some advertised pinned forms are unavailable upstream. Fixtures test refusal rather than silently using an unpinned answer. |
| Discover mapsets (OP-E23) | `list_mapsets`; [`/api/v1/mapset?include=minimal` recording](../acceptance/fixtures/recorded/evs/mapsets.json) | Unpinned catalogue; mapset versions are not NCIt releases. This is not a mapset-entry listing. |
| Page one mapset's entries (OP-E24/E25) | `list_mapset_entries`; [21 December detail and page recordings](../acceptance/request-forms/evs.md#requests) | No NCIt release selection or mapset history lookup. The cursor rejects a changed mapset version; that check does not establish a stable snapshot. |
| Read mappings / resolve stored values (OP-E24/E25 and concept maps) | `get_concept_mappings`, `resolve_stored_value`; individual mapset and `/maps` | Pinned mapset transport is not established. Source/value bindings and unavailable forms stay explicit. |
| Resolve retired concepts (OP-E21) | `resolve_retired_code`; `/history/{pin}/…/replacements` | Fixture status/action/date behavior passes. Upstream active/current semantics remain unresolved; active does not necessarily mean current. |
| Reject an unavailable release (OP-E06 variants) | Release-bound EVS content tools | Correct fixture refusals pass; they are not successful content checks. |
| Expand FHIR value sets (OP-F05) | `expand_value_set`; FHIR `/ValueSet/$expand` | Recorded unpinned support does not establish pinned expansion; the [server](../src/nci_sip_mcp/fhir.py#L23-L50) requests `$expand` unpinned, rejects a returned version that differs from the selected release ([A3.2](../spec/conventions.yaml#L34)), and pages verified results locally. [21 December 2026 observation (#1379)](https://github.com/CBIIT/nci-sip-mcp/issues/1379): FHIR `ValueSet/$expand` did not answer even at `count=1`; `metadata` and `ValueSet` search returned HTTP 200. `expand_value_set` returned `upstream_unavailable` at the deadline. |
| Licensed terminology boundary (A7.5) | Concept/error/credential-isolation contracts | Fixture credential forwarding/redaction does not establish issued access or a new licensed-content retrieval. |
| CLI version baseline | `nci-si-mcp release-info`; `/api/v1/version` | Historical recording; no owning MCP acceptance case or new version request is claimed. |

[EVS gaps and their owning tests](upstream/evs.md) cover status catalogues, polarity,
licensing, retired content, pinned forms and semantic retrieval. These gaps remain upstream
questions; successful local handling does not fill them.

**9 December 2026 — property-filtered search use cases ([#852](https://github.com/CBIIT/nci-sip-mcp/issues/852)).**
The collaborator's gap table is outdated for the three search steps below. All three are
**supported by the MCP**, with live use-case evidence recorded on 16 December. In lexical and
typeahead modes, NCIt `search_concepts` accepts an exact `property` and `propertyValue` pair,
with optional `query` and `subset` filters ([filter contract](../QUICKSTART.md#filter-evs-searches)). The
[Project Advisor observations](https://github.com/CBIIT/nci-sip-mcp/issues/852#issuecomment-7754283750)
are dated direct EVS responses, not MCP results.

| Use-case search step | Selectors for `search_concepts` | Observed directly in EVS on 9 December |
|---|---|---|
| EVS-03 — ICD-O reverse search | `property: ICD-O-3_Code`, `propertyValue: 8140/3` | Returned `C2852`. |
| EVS-06 — UNII and subset drug search | `property: FDA_UNII_Code`, `propertyValue: 3C06JJ0Z2O`, `subset: C63923` or `C128784` | Returned only `C116377` with either subset and without a subset. |
| EVS-09 — semantic-type filter | `query: lung`, `property: Semantic_Type`, `propertyValue: Neoplastic Process` | Reported 704 matches. |

**16 December 2026 UTC — [live MCP results](https://github.com/CBIIT/nci-sip-mcp/issues/852#issuecomment-7759591864).**
Five serial `search_concepts` calls in one MCP session used the implicit monthly NCIt pin
`26.11e`. EVS-03 returned `C2852`. EVS-06 returned only `C116377` with subset `C63923`
(the use-case call), without a subset, and with subset `C128784` (the history controls).
EVS-09 returned `totalKnown: 704`; only the first page was requested. The evidence records
the arguments, returned codes, provenance URLs and correlation IDs for all five calls.

**21 December 2026 — [EVS filter echoes](https://github.com/CBIIT/nci-sip-mcp/issues/867#issuecomment-7920199302).**
Two direct EVS searches on NCIt `26.11e` returned `C287` for `R16CO5Y76E`. The `P319` request
reported `property: ["P319"]`; the `FDA_UNII_Code` request reported `property: ["FDA_UNII_Code"]`.
MCP now checks each requested filter on every EVS page, including empty pages, and returns
`upstream_unavailable` for a missing, unreadable or different echo. Offline MCP tests exercise
those refusals; the two live recordings establish the echo shape, not application of filters.

### caDSR metadata, matching and registry state

[caDSR request forms](../acceptance/request-forms/cadsr.md) distinguish original recordings,
contract-crafted protected answers and unavailable forms. The 10 December spot checks were on
staging; protected production access was first observed on 28 December, below.

**21 December 2026 — production access observation ([#1380](https://github.com/CBIIT/nci-sip-mcp/issues/1380)).**
Anonymous DataElement and Form-by-ID reads returned HTTP 401. The separate production DataElement
probe with the staging credential also returned 401. An anonymous vmMatch request returned HTTP
200. These are spot checks, not a live acceptance run or a provider access policy.

**28 and 29 December 2026 (UTC) — production access with a credential.** With the credential newly
issued to this project, `list_contexts` of version 0.61.1 returned 54 contexts from production. Direct
requests returned HTTP 200 for one DataElement, one Form by ID and CDE Match. The published route
`/NCILovAPI/1.0/api/getRegistrationStatusList` returned 404. Staging was not reached. These are spot
checks, not a live acceptance run.

| Capability / operation | MCP interface and exact relative path | What is established / missing |
|---|---|---|
| Data element by ID/version or question text (OP-C01) | `get_data_element`; `/NCIAPI/1.0/api/DataElement/{id}` or `/NCIAPI/1.0/api/DataElements/ReferenceDocument` | Fixture fields, versions, statuses, citations and unique/ambiguous question matches pass. Stage's one 200 is a separate direct diagnostic. |
| Long-name lookup (OP-C02) | `get_data_element(longName=…)` | Correct `capability_unavailable`, not a successful lookup. |
| Data element permissible values (OP-C07) | `get_data_element` include; values nested in the DataElement | Standalone `/DataElement/{id}/permissibleValues` recorded 404. Nested-value contracts pass; missing values are not invented. |
| Keyword search (OP-C03, C-3) | No MCP tool or CLI command | caDSR confirmed on 10 December 2026 that keyword search is outside the supported API. See [the upstream gap](upstream/cadsr.md#cadsr-search). |
| Concept / classification filters (OP-C09, C-11) | Recorded direct caDSR paths: `/NCIAPI/1.0/api/DataElements/Concept` and `/NCIAPI/1.0/api/DataElements/Classification` | Separate from keyword search. MCP concept-linked discovery uses `find_data_elements_for_concept` through Shared SI; it does not call either path. |
| Form details (OP-C12) | `get_form`; `/NCIFormAPI.v2_0:NciFormApiRad/Form/{id}` | Recorded form/module/status handling passes against fixtures. The 21 December anonymous production Form-by-ID probe returned 401; one credentialed production read on 29 December (UTC) returned 200. |
| CRDC crosswalk/code maps (OP-C06) | `get_code_map`, `resolve_stored_value`; `/NCIAPI/1.0/api/DataElements/getCRDCList` | Fixture crosswalk/value-level binding behavior passes; no unsupported value is synthesized. |
| Permissible value by public ID (OP-C10) | `get_permissible_value`; `/NCIAPI/1.0/api/permissibleValues/{id}` | Recorded 404; tested result is unavailability. |
| Data-element matching (OP-M01) | `match_data_elements`, `harmonize_data_dictionary`; `/NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch` | caDSR has deprecated this operation; no replacement is available. Calls continue while served; withdrawal returns `upstream_unavailable`. Contract-crafted fixture answers and a 10 December successful staging MCP spot check. Direct production requests returned 200 with a credential on 29 December (UTC). |
| Value-meaning matching (OP-M02) | `match_value_meanings`; `/vmMatch/v1/vmMatch` | Recorded Male matches and crafted zero-match groups cover mixed results and empty outcomes. The Martian group comes from the owner's 30 November #638 observation. The separate 21 December anonymous production vmMatch probe returned 200. |
| LOV/context names and classification schemes (OP-C13, C-11) | `list_contexts`: `/NCILovAPI/1.0/api/v1/context_names` on staging and production; `list_classification_schemes` | Direct staging v1 GET: 200 with 54 names on 10 December. [Anonymous production probes on 15 December 2026](https://github.com/CBIIT/nci-sip-mcp/issues/921#issuecomment-7749248002) returned old route 404 and v1 401. `list_contexts` with the newly issued credential returned 54 contexts from production on 28 December. Scheme metadata/filtering is not a supported standalone scheme-list operation; fixture refusal is intentional. |
| caDSR export state (A3.8.2) | `resolve_registry_release`, `get_release_alignment`; export metadata | caDSR confirmed that objects have their own IDs and versions and the registry-wide endpoint is unsupported ([#361](https://github.com/CBIIT/nci-sip-mcp/issues/361)). The server reads the dated export listing and continues to cite live content independently. |
| Published Match/LOV contracts | `/invoke/pub.swagger:getSwaggerJsonDoc` at the contract base above | Recorded contracts support crafted tests; contract availability does not establish entitlement. |

**3 December 2026 — vmMatch no-match handling (#638).** An absent `matches` key is accepted only
with the exact string `numberOfMatches: "0"` and `apiResponse.type: "S"`; other omissions and
present malformed lists remain errors. The crafted `OP-M02` fixture combines the observed
Martian group with unchanged recorded Male groups. It reproduces MAP-02's mixed matched/no-match
condition, not its literal White/caucasian/other input or original upstream response; that
attribution remains #688. This is offline fixture evidence, not a fresh live verification or
an independently retained vmMatch schema.

The [caDSR upstream requests](upstream/cadsr.md) own missing metadata, access and capability
questions. No newly unblocked live tests are claimed from the registry-release work.

### Shared SI joins and workflows

| Capability / operation | Service, interface and evidence | Limitation / next owner |
|---|---|---|
| Graph identities and concept-to-CDE joins (OP-S01) | Shared SI SPARQL; `find_data_elements_for_concept`, `get_release_alignment`, `ground_value`; `/sparql` | Recorded queries and crafted bounds cover graph identities, roles, release mismatch and missing version. No later request recorded in this checkpoint's evidence; current graph identity not refreshed. |
| REST façade queries (OP-S02) | Shared SI REST `/si-api/v1/database/graph_names`, `/data_elements/with_concept_id`, `/data_elements/with_specific_object_class` | Historical cap/ignored-argument responses do not establish complete results. Required joins use registered SPARQL contracts, not an assumed equivalent REST replacement. |
| Permissible-value joins (OP-S04) | Shared SI SPARQL; `get_concept_for_permissible_value`, `find_data_elements_for_concept`, `resolve_stored_value` and workflow hops | Fixture graph/API-primary distinctions and unresolved references pass. No current live join or replacement endpoint validation. |
| Cohort and grounding orchestration | `expand_cohort`, `ground_value`, `harmonize_data_dictionary` | Fixture orchestration passes; this does not establish a complete live workflow or UAT journey. |

[Exact query forms](../acceptance/request-forms/ssis.md) and the
[Shared SI dependency register](upstream/ssis-dependencies.md) preserve the service's
maintenance/development gap and the coordinator's unresolved replacement assessment.
EVS SPARQL and caDSR APIs remain candidates, with no automatic alternate-upstream fallback.

### CDE AI Engine

The [25 October WAIT assessment](upstream/cadsr-ai-engine.md) is historical. The later
[#438 investigation](https://github.com/CBIIT/nci-sip-mcp/issues/438) preserves a 2 November
reported stage contract and access failure; it does not silently replace that assessment.

| Operation | Retained evidence | Missing / untested |
|---|---|---|
| OpenAPI identity | Embedded HTML reported version 2.0; selected downloaded JSON reported 1.0 | Original complete contracts were not retained. Producer.v2 spelling is not version authority; authoritative contract/schema and deployment identity remain unresolved; the reported request hostname is known. |
| getEmbeddingVariants | Historical 401, cause unknown | No repeat, entitlement comparison or model-list request recorded in this checkpoint's evidence. |
| performCDEAIMatch | No matching call | Model/revision, semantics, bounds, provenance and compatibility with CDE Match/vmMatch unestablished; no quality/latency evaluation. |

## Next checkpoints

- The project coordinator owns [#381's access/route follow-up](https://github.com/CBIIT/nci-sip-mcp/issues/381).
  As of 12 November, the single authorization was consumed and no repeat or automatic
  troubleshooting authorization existed; the current policy is above. The 403 does not establish a VPN, credential or EVS defect.
- The selected native-suite milestone depends on the offline [#479 lane](https://github.com/CBIIT/nci-sip-mcp/issues/479).
  Its later scheduled run needs its own disposition; today's in-process proposal produced
  no MCP content result and cannot count toward native-suite readiness.
- The coordinator's [#459 readiness checkpoint](https://github.com/CBIIT/nci-sip-mcp/issues/459)
  and conditional [#460 UAT](https://github.com/CBIIT/nci-sip-mcp/issues/460) require actual
  participants, client/provider and domain readiness. UAT has not run.
- Implementer/current-role-successor retains private first-attempt evidence; the Reviewer
  owns independent clearance. [#461](https://github.com/CBIIT/nci-sip-mcp/issues/461) tracks this
  publication and review. Public provenance contains safe counts/hashes, not response bodies,
  credentials or private ledger paths.

## Generated fixture expectations and historical scheduled live outcomes

These tables are generated offline by `pdm run acceptance-status`. Fixture expectations describe
the current test contract. The live table shows the stored scheduled-main outcomes. Where an
outcome has a recorded `not_live` reason, the table can add current context; unrecorded reasons
stay unrecorded. A PASS includes correct failure behavior where a capability is absent.

<!-- acceptance-status:begin -->
Fixture-mode outcome of each tool, from the expected outcomes of the 1062 tests of the acceptance suite ([acceptance/expected/fixture.json](../acceptance/expected/fixture.json)); [acceptance/README.md](../acceptance/README.md#the-report) defines the outcomes. This table is generated by `pdm run acceptance-status`.

| Group | Tools | Outcome of each tool |
|---|---|---|
| EVS tools | 14 | PASS: `resolve_release`, `get_concept`, `get_concepts`, `search_concepts`, `get_concept_hierarchy`, `expand_value_set`, `get_concept_neighborhood`, `get_concept_subsets`, `get_concept_mappings`, `resolve_retired_code`, `list_relationships`, `list_terminologies`, `list_mapsets`, `list_mapset_entries` |
| caDSR tools | 9 | PASS: `resolve_registry_release`, `get_data_element`, `match_data_elements`, `match_value_meanings`, `get_form`, `get_permissible_value`, `get_code_map`, `list_contexts`, `list_classification_schemes` |
| Cross-domain tools | 4 | PASS: `find_data_elements_for_concept`, `get_concept_for_permissible_value`, `resolve_stored_value`, `get_release_alignment` |
| Workflow tools | 3 | PASS: `ground_value`, `expand_cohort`, `harmonize_data_dictionary` |

Latest stored scheduled main live run: [39214306172](https://github.com/CBIIT/nci-sip-mcp/actions/runs/39214306172), 2026-10-19T07:10:38Z; commit [782747778543](https://github.com/CBIIT/nci-sip-mcp/commit/782747778543b0fb78498d7a3bc7e718f319475e). **Incomplete: completion unrecorded**.
Report SHA-256: `8a6ae3a9a2050838e9d1096f687e2cc1fe50fb4886be407e7628aadcb7254479`; artifact 12169206506.

| Tool | Live passed / failed / skipped | Skip reason / context |
|---|---|---|
| `resolve_release` | 1 / 0 / 17 | 17 unrecorded |
| `get_concept` | 6 / 0 / 41 | 41 unrecorded |
| `get_concepts` | 0 / 0 / 38 | 38 unrecorded |
| `search_concepts` | 0 / 0 / 79 | 79 unrecorded |
| `get_concept_hierarchy` | 1 / 0 / 50 | 50 unrecorded |
| `expand_value_set` | 0 / 0 / 47 | 47 unrecorded |
| `get_concept_neighborhood` | 0 / 0 / 55 | 55 unrecorded |
| `get_concept_subsets` | 0 / 0 / 32 | 32 unrecorded |
| `get_concept_mappings` | 1 / 0 / 33 | 33 unrecorded |
| `resolve_retired_code` | 0 / 0 / 34 | 34 unrecorded |
| `list_relationships` | 1 / 0 / 27 | 27 unrecorded |
| `list_terminologies` | 0 / 0 / 8 | 8 unrecorded |
| `list_mapsets` | 0 / 0 / 0 | — |
| `list_mapset_entries` | 0 / 0 / 0 | — |
| `resolve_registry_release` | 0 / 0 / 2 | 2 unrecorded |
| `get_data_element` | 8 / 0 / 35 | 35 unrecorded |
| `match_data_elements` | 3 / 0 / 21 | 21 unrecorded |
| `match_value_meanings` | 1 / 0 / 15 | 15 unrecorded |
| `get_form` | 1 / 0 / 27 | 27 unrecorded |
| `get_permissible_value` | 1 / 0 / 6 | 6 unrecorded |
| `get_code_map` | 1 / 0 / 33 | 33 unrecorded |
| `list_contexts` | 0 / 0 / 17 | 17 unrecorded |
| `list_classification_schemes` | 1 / 0 / 0 | — |
| `find_data_elements_for_concept` | 2 / 0 / 44 | 44 unrecorded |
| `get_concept_for_permissible_value` | 0 / 0 / 37 | 37 unrecorded |
| `resolve_stored_value` | 0 / 0 / 35 | 35 unrecorded |
| `get_release_alignment` | 0 / 0 / 10 | 10 unrecorded |
| `ground_value` | 0 / 0 / 48 | 48 unrecorded |
| `expand_cohort` | 0 / 0 / 46 | 46 unrecorded |
| `harmonize_data_dictionary` | 0 / 0 / 15 | 15 unrecorded |
| `search_data_elements` | 2 / 0 / 23 | 23 unrecorded |
| Unattributed gates | 16 / 0 / 45 | 45 unrecorded |
| **Total** | **46 / 0 / 920** | |

46 passed / 0 failed / 920 skipped. Skipped includes `not_live`, `not_implemented` and ordinary skips; only `not_live` has the reason contexts above. Passed validation/refusal tests do not establish live content retrieval. Unrecorded reasons are never inferred from current test markers.
<!-- acceptance-status:end -->
