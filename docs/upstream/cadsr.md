# caDSR upstream requirements

Generated from [catalogue.yaml](catalogue.yaml). Read the [evidence boundary](README.md) first.

## cadsr-field-spelling

**Clarify status spellings and Form API field names**

Platform requirement/operation: **OP-C01; OP-C11; OP-M01**.
Specification requirements: `get_data_element-1`, `get_form-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/379).

**Observation.** Latest 2413218/v2 supplies registrationStatus Superceded. Form 5406471 supplies publicID and latesetVersionIndicator, unlike DataElement publicId and latestVersionIndicator.

**Reproduction.** Read the linked anonymous DataElement and Form responses without credentials.

**Expected.** Document whether Superceded and Superseded are accepted filter spellings and whether publicID and latesetVersionIndicator are intentional, aliases or planned corrections.

**Impact.** Normalizing spelling or assuming consistent keys can discard or misattribute upstream metadata.

**Workaround.** Pass raw metadata through; registrationStatus remains a free string passed unchanged as a match header. Nonempty search filters remain unsupported under OP-C03.

**Acceptance criteria.** Publish exact accepted spellings and field names, including compatibility expectations; no local normalization or inferred filter support.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/data-element-2413218.json](../../acceptance/fixtures/recorded/cadsr/data-element-2413218.json) — recorded on 2026-10-26; GET cadsr /NCIAPI/1.0/api/DataElement/2413218; SHA-256 `04fbdbe474d39a8b0cc5585e3986601329c6e4ba1aa178ce7838d29e5e9de4d4`.
- [acceptance/fixtures/recorded/cadsr/form-5406471.json](../../acceptance/fixtures/recorded/cadsr/form-5406471.json) — recorded on 2026-10-03; GET cadsr /NCIFormAPI.v2_0:NciFormApiRad/Form/5406471; SHA-256 `25748e394ec5e83898095714c359969906b62c49e1b5f7e4d585638861d8d385`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_a_form_returns_its_modules_and_its_status_unchanged_a_retired_one_too` | 1 passed | 1 not_live |

## cadsr-concept-sources

**Document concept sources and compound reference semantics**

Platform requirement/operation: **OP-C06**.
Specification requirements: `get_concept_for_permissible_value-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/368).

**Observation.** The issue's 25 October sample observed NCI_CONCEPT_CODE, CTCAE_CODE, RADLEX_CODE, NCI_META_CUI, UMLS_CUI and LOINC_CODE, including C0009219 and C45255::10000. Recorded 2200604 v1 has UMLS_CUI C0332307 as representation, not a PV; recorded form 5406471 has LOINC references on CDE 5301153, not 5024313. The new source scenarios are contract-crafted from issue observations with synthetic metadata, not captures.

**Reproduction.** Read evsSource alongside conceptCode in the data element API and inspect the linked recordings; exercise the crafted cadsr/concept-sources scenario.

**Expected.** Document all source labels, missing/null evidence and compound code::value semantics without implying every concept is NCIt.

**Impact.** Treating every C-prefixed identifier as NCIt can resolve a UMLS reference against the wrong terminology.

**Workaround.** Preserve exact source/code; resolve only NCI_CONCEPT_CODE with standalone NCIt codes and return other primary references unresolved with caDSR-only provenance.

**Acceptance criteria.** LOINC, UMLS and compound primaries succeed without an NCIt concept request; unknown sources remain unchanged.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/data-element-2200604-version-1.json](../../acceptance/fixtures/recorded/cadsr/data-element-2200604-version-1.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/2200604; SHA-256 `2ac9667840a7004d7bef58983be22b0cfb15b5d26d14b85f2a13c3658c2064f2`.
- [acceptance/fixtures/recorded/cadsr/form-5406471.json](../../acceptance/fixtures/recorded/cadsr/form-5406471.json) — recorded on 2026-10-03; GET cadsr /NCIFormAPI.v2_0:NciFormApiRad/Form/5406471; SHA-256 `25748e394ec5e83898095714c359969906b62c49e1b5f7e4d585638861d8d385`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cross_domain.py::test_a_value_resolves_to_the_concept_it_stands_for_naming_both_content_states` | 1 passed | 1 not_live |

## cadsr-registry

**Publish registry identity and a verifiable pin contract**

Platform requirement/operation: **C-1; OP-C08; OP-C06; OP-M01; OP-M02; OP-C12**.
Specification requirements: `resolve_registry_release-1`, `X-21`, `get_code_map-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-6011947240).

**Observation.** The release route is recorded 404. The export folder names 2026-07-01 22:19 without a timezone while its README says daily updates; matching/forms declare no registryRelease transport. C-1 fixtures are requested future behavior.

**Reproduction.** Read the release route and the exact releasedCDEsXML-OD.zip folder row; inspect the matching/form contracts and the crafted pinned getCRDCList request/echo of the cadsr/with-registry-release scenario, crafted in memory by cadsr_with_registry_release in acceptance/src/nci_sip_acceptance/craft.py.

**Expected.** Publish stable registry identifiers, their exact syntactic form and generation dates; specify pin transport and response verification for every content, form and matching operation, including getCRDCList.

**Impact.** Export dates alone cannot support reproducible registry queries; old registry content cannot be addressed.

**Workaround.** Preserve the folder's local date unchanged with published=false; unavailable pins fail release_not_available and listed but unaddressable matching/form pins fail capability_unavailable.

**Acceptance criteria.** Every supported pin is echoed and verified; an unknown pin fails, an unpinned result is never labelled pinned, and export freshness is stated accurately.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/registry-releases.json](../../acceptance/fixtures/recorded/cadsr/registry-releases.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/registry/releases; SHA-256 `7104dba3ddd6cef86e2410d8572ee2b032e4a0593f5f6d72433275f29d953963`.
- [acceptance/fixtures/recorded/cadsr-ftp/cde-xml-listing.json](../../acceptance/fixtures/recorded/cadsr-ftp/cde-xml-listing.json) — recorded on 2026-10-03; GET cadsr-ftp /CDE/XML/; SHA-256 `3801e0ce4d9b8e2f1d717affe45fe5bd0d2533079c76e0cdc0736471b26de797`.
- [acceptance/fixtures/recorded/cadsr-ftp/cde-xml-readme.json](../../acceptance/fixtures/recorded/cadsr-ftp/cde-xml-readme.json) — recorded on 2026-10-03; GET cadsr-ftp /CDE/XML/README; SHA-256 `eb62930ae94a0faa6fb21ce086a22b65f0774c14b155c6fc24af999fee46a60b`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_without_a_registry_release_the_export_date_stands_for_it` | 1 passed | 1 not_live |
| `acceptance/tests/test_cadsr.py::test_a_published_registry_release_is_returned` | 1 passed | 1 not_live |
| `acceptance/tests/test_cadsr.py::test_a_published_registry_release_is_asked_for_and_named_with_its_date` | 1 passed | 1 not_live |

## cadsr-export-retention

**Retain twelve months of dated caDSR exports**

Platform requirement/operation: **C-1; A3.8.2**.
Specification requirements: `resolve_registry_release-1`, `X-21`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/359#issuecomment-6399041641).

**Observation.** The recorded listing names the current releasedCDEsXML-OD.zip; its README states daily updates and refers to an Archive folder for older files. These recordings do not establish immutable dated retrieval or twelve-month retention. The data-element recording describes permissible-value removals without a version change; an item version alone cannot identify content edited in place.

**Reproduction.** Inspect the recorded export listing and README and the change notes in data-element-2200604.json; this request adds no live probe.

**Expected.** Retain at least twelve months of immutable dated exports, with generation timestamps and documented retrieval by date, so a consumer can retrieve the export for the day cited.

**Impact.** Exact reproduction of a set-level answer or an item edited in place needs that day's export; current API responses and item versions do not suffice.

**Workaround.** Report supplied provenance and retrievedAt honestly. The MCP server keeps no export archive and invents no registry identifier. The sponsor's registry-contract decision remains pending.

**Acceptance criteria.** The upstream team demonstrates retrieval of dated exports spanning at least twelve months and documents generation dates, retention and retrieval. The cited existing test covers export-date discovery only, not retention; no executable MCP acceptance case is added for this upstream operational request.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr-ftp/cde-xml-listing.json](../../acceptance/fixtures/recorded/cadsr-ftp/cde-xml-listing.json) — recorded on 2026-10-03; GET cadsr-ftp /CDE/XML/; SHA-256 `3801e0ce4d9b8e2f1d717affe45fe5bd0d2533079c76e0cdc0736471b26de797`.
- [acceptance/fixtures/recorded/cadsr-ftp/cde-xml-readme.json](../../acceptance/fixtures/recorded/cadsr-ftp/cde-xml-readme.json) — recorded on 2026-10-03; GET cadsr-ftp /CDE/XML/README; SHA-256 `eb62930ae94a0faa6fb21ce086a22b65f0774c14b155c6fc24af999fee46a60b`.
- [acceptance/fixtures/recorded/cadsr/data-element-2200604.json](../../acceptance/fixtures/recorded/cadsr/data-element-2200604.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/2200604; SHA-256 `14bc9fbd482626b783f7342d4e4eb39e10423471c813cb45e8233c20eccf9bdc`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_without_a_registry_release_the_export_date_stands_for_it` | 1 passed | 1 not_live |

## cadsr-search

**Serve keyword search with named filters and visible caps**

Platform requirement/operation: **C-3; OP-C03**.
Specification requirements: `search_data_elements-1`, `search_data_elements-2`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-5966921102).

**Observation.** Keyword search is requested OP-C03, not a verified served operation; the capped search answer is crafted. The live benchmark returned upstream_unavailable. Context/workflow/registration/value-domain filter parameter names are absent from that requested form.

**Reproduction.** Use DataElement/search with keyword and pageSize from the request inventory; compare with public-id lookup. The capped answer crafted/OP-C03/search-over-cap.json is crafted in memory by cadsr_over_cap in acceptance/src/nci_sip_acceptance/craft.py. The recorded malformed-id response illustrates the HTTP-200 error convention, not a recording of keyword search.

**Expected.** A keyword endpoint with explicit filter names, registryRelease verification, pagination or a machine-readable 1000-result truncation signal. Open question for caDSR: can legitimate preferred-question-text lookup inputs exceed 2,000 Unicode characters or a 7,000-byte encoded URL target including filters/pins? The July 2026 export maximum was 1,011 characters (CDE 6148373 v1), but excludes retired/TEST/TRAINING records; the byte ceiling is conservative server policy, not measured caDSR capacity. No legitimate-input rejection has been observed; broader export and route measurements are needed.

**Impact.** Keyword-based discovery and filtering cannot be relied on live; a capped list cannot be mistaken for a known total.

**Workaround.** Public-id or preferred-question-text lookup; propagate search failures with capability guidance, no synthetic answer or alternate-route fallback.

**Acceptance criteria.** Positive, no-match, filtered and over-cap queries have distinct correct results; every requested filter is honored or explicitly rejected, and continuation/truncation is truthful.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/data-element-refused.json](../../acceptance/fixtures/recorded/cadsr/data-element-refused.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/notanumber; SHA-256 `ed10c3eb0e0477fbd90decab2dde6ca9fabb374dd7e9abe822b393b78c8edaaf`.
- [docs/evidence/phase-5/benchmark-live.json](../../docs/evidence/phase-5/benchmark-live.json) — measurement report; SHA-256 `7c55e576784413ca805d45c9a71e5fefd524188197f1216277958676102dfbbb`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_a_search_s_page_is_the_limit_given` | 1 passed | 1 not_live |
| `acceptance/tests/test_cadsr.py::test_a_search_the_platform_caps_reports_the_cap_and_no_total` | 1 passed | 1 not_live |

## cadsr-match-parameters

**Clarify Engine controls and Match 2.0 compatibility**

Platform requirement/operation: **C-6; OP-M01**.
Specification requirements: `match_data_elements-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** Match 2.0 does not take modelVariant or similarityThreshold. The distinct CDE AI Engine 1.0 contract was found in the collaborator's 2 December package and rechecked anonymously on production on 6 December 2026 (HTTP 200). It declares cde_model_variant, pv_vm_model_variant, cde_match_threshold and pv_match_threshold, GET getEmbeddingVariants and POST performCDEAIMatch under /rad/cdeai.api.producer.v2:cdeai_rad, with Basic Auth. The two threshold descriptions state 0–1 and default 0.5, without JSON Schema bounds. The project's recorded credentialed staging GET on 3 December returned 401; anonymous staging and production operation GETs also returned 401. The [updated evaluation](cadsr-ai-engine.md) supersedes the 25 October contract-discovery blocker, not the need for authorized compatibility and paired-quality evidence. These are different API fields, not proven aliases for the existing MCP parameters. On 9 December 2026, the caDSR lead ([statement relayed by the owner](https://github.com/CBIIT/nci-sip-mcp/issues/840#issuecomment-7564921381)) said: "I would not recommend bothering with using the CDE Match Keyword, we left it out there for anyone who might be using so they have time to migrate to CDE SI Engine." This records the legacy status of the CDE Match operation that `match_data_elements` calls. The SI Engine questions remain in [#686](https://github.com/CBIIT/nci-sip-mcp/issues/686).

**Reproduction.** Compare the two recorded contracts; inspect the Engine's matchRequest definition and recorded access refusals. The frozen Phase 5 fixture test guards current Match 2.0 parameter rejection, not Engine operation availability.

**Expected.** Explicitly document Match 2.0's excluded controls and the Engine's model identifiers, threshold semantics and runtime bounds; clarify response compatibility and supported access without treating the APIs as interchangeable.

**Impact.** The current MCP cannot tune Match 2.0 through Engine-only fields; adopting the Engine requires an authorized compatibility evaluation and a separate owner decision.

**Workaround.** caDSR has deprecated the CDE Match operation; no replacement is available. match_data_elements and harmonize_data_dictionary continue calling it while caDSR serves it, with withdrawal reported as upstream_unavailable through the existing error path ([approved disposition](https://github.com/CBIIT/nci-sip-mcp/issues/841#issuecomment-7566917276)). Continue to reject unsupported Match 2.0 parameters as invalid_request. Keep the discovered Engine contract and dated access evidence separate; no adapter switch, argument translation or alternate-origin retry is implemented here.

**Acceptance criteria.** Match 2.0 exclusions and Engine controls are unambiguous; supported Engine controls measurably affect declared result semantics under authorized access, unsupported values fail explicitly, and any MCP adoption follows a separate specification decision.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr-contracts/cde-match.json](../../acceptance/fixtures/recorded/cadsr-contracts/cde-match.json) — recorded on 2026-10-03; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `1086ef480d7afa2137b9ad67ce45a07a63ba85e3ec44769c008d4556110941b6`.
- [acceptance/fixtures/recorded/cadsr-contracts/cde-ai-engine.json](../../acceptance/fixtures/recorded/cadsr-contracts/cde-ai-engine.json) — recorded on 2026-12-06; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `8fd00f55ad3b21d834b3161e363671074ec13c7dcf37cbc3f10f4d88cc87b62c`.
- [docs/evidence/cadsr-ai-engine/access.json](../../docs/evidence/cadsr-ai-engine/access.json) — dated access evidence; SHA-256 `d89ff7357aa3e41308550a712c3a3c3d9ca5262b16f3d69e60607806b471b4c0`.
- [docs/upstream/cadsr-ai-engine.md](../../docs/upstream/cadsr-ai-engine.md) — document; SHA-256 `b548bf1de9240bc2dfef5bb7ef0c1d199af26c0b6ba1c7304ba2e4d3eda41bf0`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_what_the_platform_does_not_take_is_an_invalid_request_never_ignored` | 3 passed | 3 not_live |

## cadsr-access

**Provide access for CDE Match and lists of values**

Platform requirement/operation: **C-6; OP-M01; OP-C13**.
Specification requirements: `match_data_elements-1`, `list_contexts-1`, `harmonize_data_dictionary-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-5966334217).

**Observation.** Anonymous calls are recorded 401. A credential has been issued for caDSR staging only; protected staging attempts were recorded as 401 on 24 November 2026 (https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7139797516; direct HTTP, not an MCP acceptance run); the cause was not inferred. On 25 November 2026 a collaborator's MCP run (unified stdio client; [#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7176019142)) recorded returned staging CDE Match matches for three observations, `MAP-07.match`, `MAP-07.dictionary` and `BASE-04.program-b`; that is not proof that every matching operation succeeds. Whether that run held a credential, and which, is unknown, so it does not show that the earlier credential was restored, explain the 401s, or establish lists-of-values, contexts or AI Engine access. On 2 December 2026 the same collaborator's MCP run recorded five staging CDE Match, five vmMatch and two Form API OK observations, with overlapping groups ([counts, IDs and limits](collaborator-2026-12-02.md)); its server version and credential identity are unknown, and it records no lists-of-values call. The issued credential's separate 5 December direct-HTTP request still returned 401 ([#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7432534180)). On 10 December 2026 the reactivated staging credential returned 200 for MCP CDE Match (three matches) and direct GET `/rad/NCILovAPI/1.0/api/v1/context_names` (54 names). Both the legacy `getContextNames` path and `v1/getContextNames` returned 404. [#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7598102512) records the exact calls. The sanitized recording drives an offline MCP test. On 15 December 2026 at 15:44 EST, [anonymous production probes](https://github.com/CBIIT/nci-sip-mcp/issues/921#issuecomment-7749248002) returned 404 for the legacy `getContextNames` route and 401 for `v1/context_names`. Production v1 requires an authorized production credential; authenticated access has not been verified. The unrelated-input CDE Match case still returns a malformed-match error (#639). Credentialed fixture answers follow published contracts and are crafted. Live matching and harmonization measurements returned upstream errors. The 25 October 2026 Engine evaluation could not find its contract in the sources then reviewed. The [updated Engine evaluation dated 6 December 2026](cadsr-ai-engine.md) records the separately published Basic Auth contract, anonymous operation refusals and the 3 December credentialed staging refusal; that resolves contract discovery, not authorized operation access or parity with Match 2.0.

**Reproduction.** Repeat the recorded anonymous requests; after access is provided, re-record with an environment-supplied credential and never write its value to evidence.

**Expected.** Restore or verify authorized access for this project's staging credential, or provide a documented public tier, with a stable access policy.

**Impact.** The issued credential worked for the two recorded staging operations on 10 December; this does not establish access to other lists of values, matching inputs or production.

**Workaround.** Use `/NCILovAPI/1.0/api/v1/context_names` for `list_contexts` on staging and production. Offline fixtures and the dated live observations are separate evidence.

**Acceptance criteria.** Authorized requests return real identities, scores/rules and contexts that pass the same assertions; unauthorized requests fail explicitly and credentials reach only the intended origin.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/cde-match-refused-object.json](../../acceptance/fixtures/recorded/cadsr/cde-match-refused-object.json) — recorded on 2026-10-03; POST cadsr /NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch; SHA-256 `ed6330ea604fc467f0c1dcf26584c4c8ac4f672d700b09a459ed5a14fa99731a`.
- [acceptance/fixtures/recorded/cadsr/context-names-refused.json](../../acceptance/fixtures/recorded/cadsr/context-names-refused.json) — recorded on 2026-10-03; GET cadsr /NCILovAPI/1.0/api/getContextNames; SHA-256 `8bf9285e06a75a9b417aafbb1f38218f018d170bb154c4890455d422d2dc3bce`.
- [acceptance/fixtures/recorded/cadsr-contracts/cde-match.json](../../acceptance/fixtures/recorded/cadsr-contracts/cde-match.json) — recorded on 2026-10-03; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `1086ef480d7afa2137b9ad67ce45a07a63ba85e3ec44769c008d4556110941b6`.
- [acceptance/fixtures/recorded/cadsr-contracts/lists-of-values.json](../../acceptance/fixtures/recorded/cadsr-contracts/lists-of-values.json) — recorded on 2026-10-03; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `0cf8fa218acbfb7ff47c2861cae4edcb0e04d21d434432e4e9eff7b9ebe1fdc8`.
- [docs/evidence/phase-5/benchmark-live.json](../../docs/evidence/phase-5/benchmark-live.json) — measurement report; SHA-256 `7c55e576784413ca805d45c9a71e5fefd524188197f1216277958676102dfbbb`.
- [docs/upstream/collaborator-2026-12-02.md](../../docs/upstream/collaborator-2026-12-02.md) — document; SHA-256 `f755f151833a5297e547ee9795c26071736496aec2c13691c0639982c5832f3e`.
- [tests/fixtures/cadsr/staging-context-names-2026-12-10.json](../../tests/fixtures/cadsr/staging-context-names-2026-12-10.json) — measurement report; SHA-256 `b5c01f33a405dee832ad39d9115f44f9cc10a22bfb4978d859a01a3557c7d02c`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_data_element_matches_are_scored_and_rule_attributed_as_the_platform_says` | 1 passed | 1 not_live |
| `acceptance/tests/test_cadsr.py::test_the_contexts_are_the_registry_s_context_names` | 1 passed | 1 not_live |
| `acceptance/tests/test_workflow.py::test_each_column_is_matched_once_and_the_unmatched_are_listed` | 1 passed | 1 not_live |

## cadsr-match-wire

**Reconcile matching request and sentinel semantics**

Platform requirement/operation: **C-6; OP-M01; OP-M02**.
Specification requirements: `match_data_elements-1`, `match_value_meanings-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-6011568485).

**Observation.** CDE Match's contract declares one object, but the issue reports a successful array request in September; both recorded forms now get 401. vmMatch's published header descriptions conflict with its recorded Restricted/match wire form. Recorded crosswalkCode=NA is interpreted as no crosswalk, pending confirmation.

**Reproduction.** With approved access, compare object and array CDE requests; compare vmMatch header descriptions with the recorded Male request and inspect its NA crosswalk fields.

**Expected.** Publish one authoritative body/header mapping and declare whether NA is a reserved sentinel or a possible real crosswalk identifier.

**Impact.** Consumers otherwise implement incompatible wire forms or expose a sentinel as a real mapping.

**Workaround.** CDE uses the published single object; VM uses the approved recorded mapping with no alternate-header fallback; NA yields no crosswalk.

**Acceptance criteria.** Contract examples execute successfully, unsupported forms fail explicitly, and a sentinel cannot be confused with a real code system.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/cde-match-refused.json](../../acceptance/fixtures/recorded/cadsr/cde-match-refused.json) — recorded on 2026-10-03; POST cadsr /NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch; SHA-256 `611e1e8f3ffd99e28311683e2797a47ac6b0bb82e66907326068c782187a1040`.
- [acceptance/fixtures/recorded/cadsr/cde-match-refused-object.json](../../acceptance/fixtures/recorded/cadsr/cde-match-refused-object.json) — recorded on 2026-10-03; POST cadsr /NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch; SHA-256 `ed6330ea604fc467f0c1dcf26584c4c8ac4f672d700b09a459ed5a14fa99731a`.
- [acceptance/fixtures/recorded/cadsr-contracts/cde-match.json](../../acceptance/fixtures/recorded/cadsr-contracts/cde-match.json) — recorded on 2026-10-03; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `1086ef480d7afa2137b9ad67ce45a07a63ba85e3ec44769c008d4556110941b6`.
- [acceptance/fixtures/recorded/cadsr/vm-match-male.json](../../acceptance/fixtures/recorded/cadsr/vm-match-male.json) — recorded on 2026-10-03; POST cadsr /vmMatch/v1/vmMatch; SHA-256 `739daa720101c52a2d6749e112dd98ec2097a8faa5b97c46d40d74824403502e`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_data_element_matches_are_scored_and_rule_attributed_as_the_platform_says` | 1 passed | 1 not_live |
| `acceptance/tests/test_cadsr.py::test_value_meaning_matches_are_the_platform_s_in_its_order_with_their_rule` | 1 passed | 1 not_live |

## cadsr-vmmatch-result-semantics

**Clarify whether vmMatch results are NCIt-grounded or NCIt-only**

Platform requirement/operation: **OP-M02**.
Specification requirements: `match_value_meanings-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/840#issuecomment-7564921381).

**Observation.** On 9 December 2026, the caDSR lead, relayed by the owner, said: "Also VM Match is actually a match to NCIt concepts." The saved 3 October 2026 response for Male contains ten matches, with `permissibleValueName` null in all ten. Six have `itemType: Concept`: five NCIt codes (C20197, C46107, C46109, C46112, C227078) with `evsSource: NCI_CONCEPT_CODE`, and SNOMED-CT 248153007 with `evsSource: SNOMED-CT_CODE`. Four have `itemType: ValueMeaning`: three NCIt C20197 items and one `concept: "Male"` with `evsSource` null. These are counts from the saved response, not a new live call.

**Reproduction.** Count the ten items in response.body.matchResults[0].matches in the linked recording, retaining each itemType, concept, evsSource and permissibleValueName.

**Expected.** Does "a match to NCIt concepts" mean that value meanings are grounded in NCIt concepts, or that vmMatch should return only NCIt concepts? If the latter, explain or correct the recorded ValueMeaning items, SNOMED-CT match and uncoded match.

**Impact.** An NCIt-only description would conceal the mixed item types and sources in the recorded response.

**Workaround.** Keep the statement attributed and the recorded differences visible; do not rename match_value_meanings based on this statement alone.

**Acceptance criteria.** caDSR states the intended result types and concept-source semantics and explains the recorded items or confirms them as upstream defects.

**When this changes.** After caDSR answers, return a more precise description to the owner for any specification or QUICKSTART change. If vmMatch should return only NCIt concepts, report the ValueMeaning items, SNOMED-CT match and uncoded match as upstream defects; they are not a reason to rename `match_value_meanings`.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/vm-match-male.json](../../acceptance/fixtures/recorded/cadsr/vm-match-male.json) — recorded on 2026-10-03; POST cadsr /vmMatch/v1/vmMatch; SHA-256 `739daa720101c52a2d6749e112dd98ec2097a8faa5b97c46d40d74824403502e`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_value_meaning_matches_are_the_platform_s_in_its_order_with_their_rule` | 1 passed | 1 not_live |

## cadsr-match-latency

**Improve matching response times so input limits can be measured**

Platform requirement/operation: **C-6; OP-M01; OP-M02**.
Specification requirements: `X-5`, `match_value_meanings-1`, `match_data_elements-1`, `harmonize_data_dictionary-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-5968476814).

**Observation.** The issue reports Unknown timing out with HTTP 504 at 10.6 seconds on 3 October, while Not Applicable and Other, specify completed near two seconds; those timings are not in the Male fixture. The specification cites a separate 10 September observation of 15.5 seconds for one vmMatch value. Neither observation measures CDE Match capacity. The owner selected separate provisional limits in #672 D8, delivered by #796; #797 waits for response-time improvement before measuring replacements.

**Reproduction.** Under authorized access, measure representative vmMatch and CDE Match total-input workloads separately, recording call counts, latency, deadline headroom and the effect of excluding permissible values on CDE Match results. The linked frozen Phase 5 test covers timeout behavior, not these later limits or a capacity measurement.

**Expected.** Improve vmMatch and CDE Match response times and state supported deadlines or a defined asynchronous/bounded alternative, so representative total-input measurements can establish separate limits (#797).

**Impact.** Slow calls and unbounded aggregate work can exhaust a workflow deadline; excluding permissible values can affect CDE Match results.

**Workaround.** Enforce at most ten sample values per column and, independently, ten permissible values per entity; oversized lists fail invalid_request before upstream work, never truncate silently. These are provisional owner-selected policies, not measured capacity. vmMatch sample batching was already ten; the issue is aggregate work. Keep bounded timeouts and structured errors. The vmMatch timing proves neither CDE Match capacity nor that ten-by-ten completes within the deadline.

**Acceptance criteria.** After the platform improvement, representative measurements record total inputs, per-call latency, deadline headroom and the effect of excluded permissible values, separately for both operations; the owner selects evidence-based limits in #797. Timeouts remain explicit failures.

**When this changes.** Replace the two provisional limits with separately measured total-input limits through #797 and its specification decision; retain validation before upstream work. Faster responses alone do not justify an arbitrary increase, and vmMatch measurements will not set the CDE Match limit.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/vm-match-male.json](../../acceptance/fixtures/recorded/cadsr/vm-match-male.json) — recorded on 2026-10-03; POST cadsr /vmMatch/v1/vmMatch; SHA-256 `739daa720101c52a2d6749e112dd98ec2097a8faa5b97c46d40d74824403502e`.
- [acceptance/request-forms/cadsr.md](../../acceptance/request-forms/cadsr.md) — document; SHA-256 `7eae9a6c8ddf548567b9cf7ff7d67f01f0b85d7a6f5917f86cdc9066c89ebe8a`.
- [spec/tools.yaml](../../spec/tools.yaml) — document; SHA-256 `e1ed38da7ed3c39ada6270794ce25e9160b2455e0151e84700b01dc3fafb183b`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_matching_slower_than_the_match_timeout_is_a_timeout` | 2 passed | 2 not_live |

## cadsr-vmmatch-ranking

**Publish vmMatch ranking or stable result-size controls**

Platform requirement/operation: **C-6; OP-M02**.
Specification requirements: `match_value_meanings-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/424).

**Observation.** The retained 7 December capture reports 62 matches for other. The owner's #424 S2b decision records no scores and no rule ordering in that answer; no ranking contract or stable continuation is established by the capture.

**Reproduction.** Inspect the complete saved response linked from the 7 December report for scores, ordering and continuation metadata; compare with the published vmMatch contract. No new call is needed for this evidence.

**Expected.** Publish scores or ranking semantics, a supported limit header, or stable paging that identifies continuation within the same result set.

**Impact.** Without ranking a subset cannot be called best; without stable continuation a second request cannot promise the remainder of the first answer.

**Workaround.** Return the complete upstream-order match set with per-item provenance, no per-value match-count limit and no best-match cut (#424 S2b). Response-byte, timeout and deadline bounds still apply; a bound failure is not a partial success.

**Acceptance criteria.** Documented scores/ranking explain any relevance claim; a limit has an explicit truncation signal, or stable pages preserve upstream order without gaps or duplicates in the original result set. A fresh unlimited call is not represented as the original remainder.

**When this changes.** With demonstrated caller need and a specification decision, offer an explicit caller limit as a disclosed truncated upstream-order subset, or expose stable platform paging. Use best only if published ranking justifies it; a limit alone supplies no ranking. A fresh unlimited retry remains a new answer, not guaranteed continuation.

Evidence (linked request/response files retain their original form):

- [docs/upstream/cadsr-vmmatch-2026-12-07.md](../../docs/upstream/cadsr-vmmatch-2026-12-07.md) — document; SHA-256 `bce0f0c447d965a4c92727890b51182954a8a5ce6e46beb13df0721dcc864921`.
- [acceptance/fixtures/recorded/cadsr/vm-match-male.json](../../acceptance/fixtures/recorded/cadsr/vm-match-male.json) — recorded on 2026-10-03; POST cadsr /vmMatch/v1/vmMatch; SHA-256 `739daa720101c52a2d6749e112dd98ec2097a8faa5b97c46d40d74824403502e`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_value_meaning_matches_are_the_platform_s_in_its_order_with_their_rule` | 1 passed | 1 not_live |

## cadsr-vmmatch-input-pairing

**Make vmMatch input-to-group identity explicit**

Platform requirement/operation: **C-6; OP-M02**.
Specification requirements: `match_value_meanings-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/672).

**Observation.** The retained vmMatch responses group matches under name. #672 D1, delivered by #755, requires each returned match to carry the input value that group answers; the frozen Phase 5 table predates that added field.

**Reproduction.** Inspect each group's name against the submitted name values, including reordered groups and repeated inputs. Confirm whether name is guaranteed to equal the submitted input; do not assume response position identifies it.

**Expected.** Echo the input unchanged or provide a request index in each result group, with documented behavior for repeated values and response reordering; confirm the name equality guarantee.

**Impact.** Name-only grouping cannot distinguish occurrences of identical inputs and depends on names remaining unchanged.

**Workaround.** Identify each match's value from its vmMatch group name, requiring the complete group-name multiset to equal the submitted values; unidentified groups fail as upstream errors, never pair by position. Current owning test is [test_each_value_meaning_match_names_its_exact_input_value](../../acceptance/tests/test_cadsr.py) (post-Phase-5).

**Acceptance criteria.** Every group identifies its submitted input unambiguously through a documented request index or exact echo, with repetition and reordering rules; no group is silently attributed to another value.

**When this changes.** Use the published request index or echoed input to establish pairing instead of relying only on group names; keep each match's exact input value and reject inconsistent groups. An index can distinguish repeated occurrences; an echo alone identifies their shared value, not separate occurrences.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/vm-match-male.json](../../acceptance/fixtures/recorded/cadsr/vm-match-male.json) — recorded on 2026-10-03; POST cadsr /vmMatch/v1/vmMatch; SHA-256 `739daa720101c52a2d6749e112dd98ec2097a8faa5b97c46d40d74824403502e`.
- [docs/upstream/cadsr-vmmatch-2026-12-07.md](../../docs/upstream/cadsr-vmmatch-2026-12-07.md) — document; SHA-256 `bce0f0c447d965a4c92727890b51182954a8a5ce6e46beb13df0721dcc864921`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_value_meaning_matches_are_the_platform_s_in_its_order_with_their_rule` | 1 passed | 1 not_live |

## cadsr-forms

**Supply a public released form and clarify form lookup**

Platform requirement/operation: **OP-C12; C-1**.
Specification requirements: `get_form-1`, `X-15`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-6011947240).

**Observation.** The known anonymous v2 example is RETIRED ARCHIVED; v1 access and discovery limitations are recorded in the issue. An unknown form is HTTP 200, form=null, type E, indistinguishable from a genuine failure using that exact shape.

**Reproduction.** Fetch v2 Form/5406471 and Form/99999999; obtain a released public form identifier or a documented keyword discovery route.

**Expected.** Provide a released test form, document Form/query's supported identifiers and optional keyword search, and distinguish absence from internal failure using 404 or a machine-readable absence code.

**Impact.** Released-form behavior lacks a public example; identical absence/error shapes cannot be classified perfectly.

**Workaround.** Preserve retired status; accept identifiers only; interpret only the approved validated-id HTTP-200/null-form/type-E shape as not_found. Other errors use X-15.

**Acceptance criteria.** Released and retired fixtures preserve their real statuses/modules; unknown IDs are distinct from failures, and registry pins follow the C-1 contract before being offered.

**When this changes.** Once Form-by-ID supplies an explicit absence signal, map that documented signal to not_found and remove the ambiguous HTTP-200/null-form/type-E exception. Keep genuine failures on the common X-15 error path; do not classify by message text or make a second request.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/form-5406471.json](../../acceptance/fixtures/recorded/cadsr/form-5406471.json) — recorded on 2026-10-03; GET cadsr /NCIFormAPI.v2_0:NciFormApiRad/Form/5406471; SHA-256 `25748e394ec5e83898095714c359969906b62c49e1b5f7e4d585638861d8d385`.
- [acceptance/fixtures/recorded/cadsr/form-unknown.json](../../acceptance/fixtures/recorded/cadsr/form-unknown.json) — recorded on 2026-10-03; GET cadsr /NCIFormAPI.v2_0:NciFormApiRad/Form/99999999; SHA-256 `9b0921daa6b31b4939d89874b4b996051c1d4a85e956030cca04901f650dbcc7`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_a_form_returns_its_modules_and_its_status_unchanged_a_retired_one_too` | 1 passed | 1 not_live |
| `acceptance/tests/test_cadsr.py::test_an_unknown_form_answered_inside_an_http_200_is_not_found` | 1 passed | 1 not_live |

## cadsr-errors

**Distinguish invalid input, absence and upstream failure**

Platform requirement/operation: **OP-C01; OP-C09; X-15**.
Specification requirements: `X-15`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-5969077942).

**Observation.** Recorded invalid IDs and absence are HTTP 200 with different apiResponse envelopes; missing conceptCode is reported in the issue as an empty type-S success. Without Accept, recorded endpoints answer HTML.

**Reproduction.** Use the recorded unknown/malformed ID requests and omit conceptCode on DataElements/Concept?headerOnly=true; compare requests with and without Accept:application/json.

**Expected.** Return 400 for missing/invalid arguments, 404 for absence, appropriate failure status otherwise, and a consistent JSON error contract.

**Impact.** A caller may confuse a faulty request or server failure with a legitimate empty result.

**Workaround.** Validate caller input, explicitly ask for JSON, and classify known masked-error envelopes centrally without parsing arbitrary error prose.

**Acceptance criteria.** Valid no-match, invalid input, missing content and outage probes produce distinct structured outcomes; no error becomes an empty success.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/data-element-unknown.json](../../acceptance/fixtures/recorded/cadsr/data-element-unknown.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/99999999; SHA-256 `3d77e7c7940087d30bcf2339f0796136b0d3607b8da37eded431fe773eb4c4f5`.
- [acceptance/fixtures/recorded/cadsr/data-element-refused.json](../../acceptance/fixtures/recorded/cadsr/data-element-refused.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/notanumber; SHA-256 `ed10c3eb0e0477fbd90decab2dde6ca9fabb374dd7e9abe822b393b78c8edaaf`.
- [acceptance/fixtures/recorded/cadsr/data-element-2200604-html.json](../../acceptance/fixtures/recorded/cadsr/data-element-2200604-html.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/2200604; SHA-256 `eb076396dde08cfe42c72ed410ec25f02a69c45978abecca0f4e704ae65ecc07`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_a_refusal_inside_an_http_200_is_an_invalid_request` | 1 passed | 1 not_live |
| `acceptance/tests/test_cadsr.py::test_html_where_json_was_asked_for_is_an_upstream_error` | 1 passed | 1 not_live |

## cadsr-discovery

**Complete permissible-value and classification discovery**

Platform requirement/operation: **OP-C07; OP-C10; OP-C13; C-11**.
Specification requirements: `get_permissible_value-1`, `list_contexts-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** Standalone permissible-value paths return 404; values are nested in data elements. Classification filtering is served, but it is not a catalogue of schemes.

**Reproduction.** Compare the recorded permissible-value routes with DataElement/2200604 and the classification filter for scheme 3685569 version 1.

**Expected.** Document and serve identifier-based permissible-value lookup and an explicit classification-scheme catalogue, with paging and registry identity.

**Impact.** Clients cannot discover schemes or resolve a permissible value directly through the published operation inventory.

**Workaround.** Return capability_unavailable for unsupported standalone operations; do not invent values from unrequested data or present a filtered list as a catalogue.

**Acceptance criteria.** Known/unknown value IDs resolve distinctly and the catalogue enumerates actual scheme identities with bounded continuation and no silent cap.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/permissible-values.json](../../acceptance/fixtures/recorded/cadsr/permissible-values.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/2200604/permissibleValues; SHA-256 `997cf0b7cd6993fbb17387defd88d5cebcecef3376d2215001bfadb018a7037c`.
- [acceptance/fixtures/recorded/cadsr/permissible-value-9192925.json](../../acceptance/fixtures/recorded/cadsr/permissible-value-9192925.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/permissibleValues/9192925; SHA-256 `1926a89787f0f0f5d2f2d4446622056cbf2e07812938993bb29d25d207981b06`.
- [acceptance/fixtures/recorded/cadsr/classification-3685569.json](../../acceptance/fixtures/recorded/cadsr/classification-3685569.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElements/Classification; SHA-256 `3b53e54ff1f9f6ef5a1ccd80e1df43bcce7a4ca3903e046f2534e5f10d746d19`.
- [acceptance/request-forms/cadsr.md](../../acceptance/request-forms/cadsr.md) — document; SHA-256 `7eae9a6c8ddf548567b9cf7ff7d67f01f0b85d7a6f5917f86cdc9066c89ebe8a`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_a_capability_the_platform_lacks_is_unavailable_never_empty` | 4 passed | 4 not_live |

## cadsr-concept-release

**Name the NCIt release behind concept links**

Platform requirement/operation: **OP-C09; C-1**.
Specification requirements: `find_data_elements_for_concept-3`, `find_data_elements_for_concept-4`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-5971715792).

**Observation.** caDSR REST's concept links do not name their NCIt release; Shared SI's NCIt graph does. The two surfaces have distinct content states and can return different rows.

**Reproduction.** Compare concept C17357 on the recorded caDSR REST and Shared SI forms and inspect each identity record; never compare their rows as if they were one snapshot.

**Expected.** Name the NCIt release or concept-load state in each link response, alongside the registry state, with a verification contract. For Shared SI joins, publish the NCIt version and date on every relevant graph and align the version with EVS releases (#672 D4, #794); caDSR freshness remains a separate identity.

**Impact.** A descendant-expanded join needs a verifiable NCIt hierarchy release; an explicit release also requires verification for exact-code references, which do not themselves traverse the hierarchy.

**Workaround.** Use Shared SI with both actual graph identities. An explicit release is compared with the NCIt graph version even for exact reads; expansion additionally requires EVS hierarchy alignment. With neither explicit release nor expansion, report only the graph-supplied version/date and omit release if its version is absent; do not discover, substitute or backfill EVS state, even when the session holds an EVS pin (#794).

**Acceptance criteria.** Graphs consistently supply their own NCIt version/date aligned with the addressed EVS hierarchy, while retaining independent caDSR identity. Explicit releases and descendant expansion agree with the NCIt graph version or fail with release_mismatch (different) or release_not_available (absent); an unpinned exact join still makes no EVS equality claim.

**When this changes.** With complete graph-owned versions aligned with EVS, exact-code graph provenance can consistently carry the supplied version/date instead of sometimes omitting release. Keep explicit-release checks and hierarchy alignment; do not replace graph identity with EVS identity or claim that NCIt version alignment proves caDSR freshness.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/concept-c17357.json](../../acceptance/fixtures/recorded/cadsr/concept-c17357.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElements/Concept; SHA-256 `6db9648a1fe56ec7239f3b418a45341252e4d6c558d474b6786340cc48883126`.
- [acceptance/fixtures/recorded/ssis-sparql/graph-identities.json](../../acceptance/fixtures/recorded/ssis-sparql/graph-identities.json) — recorded on 2026-10-03; POST ssis-sparql /sparql; SHA-256 `1766c631d26999e22a5062f00c9fd4c83ddb3ec8150cc02128af1986bb4b84c6`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cross_domain.py::test_an_answer_of_the_shared_si_service_names_both_graphs_and_both_content_states` | 1 passed | 1 not_live |
