# caDSR upstream requirements

Generated from [catalogue.yaml](catalogue.yaml). Read the [evidence boundary](README.md) first.

## cadsr-field-spelling

**Clarify status spellings and Form API field names**

Platform requirement/operation: **OP-C01; OP-C11; OP-M01**.
Specification requirements: `get_data_element-1`, `get_form-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/379).

**Observation.** Latest 2413218/v2 supplies registrationStatus Superceded. Form 5406471 supplies publicID and latesetVersionIndicator, unlike DataElement publicId and latestVersionIndicator. On 29 December 2026 (UTC) the published list of accepted values, GET /rad/NCILovAPI/1.0/api/getRegistrationStatusList, answered 404 in production with a credential, so the accepted spelling stays unknown ([#1188](https://github.com/CBIIT/nci-sip-mcp/issues/1188)).

**Reproduction.** Inspect the linked recorded DataElement and Form responses offline.

**Expected.** Document whether Superceded and Superseded are accepted filter spellings and whether publicID and latesetVersionIndicator are intentional, aliases or planned corrections.

**Impact.** Normalizing spelling or assuming consistent keys can discard or misattribute upstream metadata.

**Workaround.** Pass raw metadata through; registrationStatus remains a free string passed unchanged as a match header.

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

## cadsr-export-retention

**Keep the existing dated caDSR exports**

Platform requirement/operation: **C-07; A3.8.2**.
Specification requirements: `resolve_registry_release-1`, `X-21`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/361#issuecomment-7609102212).

**Observation.** The recorded export README states daily updates and refers to an Archive folder for older files. On 10 December 2026, caDSR confirmed that individual registry objects have public IDs and versions, the registry-wide endpoint is unsupported, and caDSR does not record the NCIt release behind concept references. The item's dateModified does not move when its value domain or data element concept changes: cite the public ID, version and dateModified of each cited record, where supplied. The registry identity and per-reference release requests are withdrawn. Checking references against a selected NCIt release is tracked in #924.

**Reproduction.** Inspect the recorded export listing and README and the change notes in data-element-2200604.json; this request adds no live probe.

**Expected.** Keep the existing dated export files. Which files to retain and how often remains open for the knowledge-sharing sessions.

**Impact.** Exact reproduction of a set-level answer or an item edited in place needs that day's export; current API responses and item versions do not suffice.

**Workaround.** The server reports the export's generation date separately from live API retrieval times. No database snapshot or new environment is needed.

**Acceptance criteria.** The existing dated exports remain available. The cited test covers export-date discovery; retention is an upstream operational request.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr-ftp/cde-xml-listing.json](../../acceptance/fixtures/recorded/cadsr-ftp/cde-xml-listing.json) — recorded on 2026-10-03; GET cadsr-ftp /CDE/XML/; SHA-256 `3801e0ce4d9b8e2f1d717affe45fe5bd0d2533079c76e0cdc0736471b26de797`.
- [acceptance/fixtures/recorded/cadsr-ftp/cde-xml-readme.json](../../acceptance/fixtures/recorded/cadsr-ftp/cde-xml-readme.json) — recorded on 2026-10-03; GET cadsr-ftp /CDE/XML/README; SHA-256 `eb62930ae94a0faa6fb21ce086a22b65f0774c14b155c6fc24af999fee46a60b`.
- [acceptance/fixtures/recorded/cadsr/data-element-2200604.json](../../acceptance/fixtures/recorded/cadsr/data-element-2200604.json) — recorded on 2026-10-03; GET cadsr /NCIAPI/1.0/api/DataElement/2200604; SHA-256 `14bc9fbd482626b783f7342d4e4eb39e10423471c813cb45e8233c20eccf9bdc`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_without_a_registry_release_the_export_date_stands_for_it` | 1 passed | 1 not_live |

## cadsr-search

**Data element keyword search is outside the supported API**

Platform requirement/operation: **C-3; OP-C03**.
Specification requirements: `get_data_element-2`, `find_data_elements_for_concept-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/915).

**Observation.** On 10 December 2026 the caDSR federal lead confirmed that data element keyword search is outside the supported API. The historical live benchmark and 2 December collaborator run encountered errors on the requested OP-C03 route. The retired capped and empty keyword-search fixtures were synthetic. The recorded concept and classification filters are separate APIs.

**Reproduction.** Read the historical benchmark and collaborator observation alongside the confirmation in the source issue. No new live probe is required.

**Expected.** Keep keyword search documented as unavailable. The preferred-question-text route still has an open capacity question for caDSR about the 2,000 Unicode character and 7,000 encoded byte server limits in the get_data_element specification.

**Impact.** Free-text keyword discovery and its requested filters are no longer exposed through MCP or CLI.

**Workaround.** Use get_data_element by public ID or preferred question text, or find_data_elements_for_concept when the NCIt concept is known.

**Acceptance criteria.** The cited fixture tests cover the supported question-text and concept-linked routes. They establish no keyword, semantic or hybrid search capability.

Evidence (linked request/response files retain their original form):

- [docs/evidence/phase-5/benchmark-live.json](../../docs/evidence/phase-5/benchmark-live.json) — measurement report; SHA-256 `7c55e576784413ca805d45c9a71e5fefd524188197f1216277958676102dfbbb`.
- [docs/upstream/collaborator-2026-12-02.md](../../docs/upstream/collaborator-2026-12-02.md) — document; SHA-256 `d324b76afff8e6be3743d0d5627ab9bef7120366d435bd6dcb90edd7632be0eb`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_a_question_text_one_data_element_has_finds_it` | 1 passed | 1 not_live |
| `acceptance/tests/test_cross_domain.py::test_the_data_elements_are_the_concept_s_and_with_expansion_its_descendants_too` | 2 passed | 2 not_live |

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
- [docs/upstream/cadsr-ai-engine.md](../../docs/upstream/cadsr-ai-engine.md) — document; SHA-256 `7f87b92c587a2c88ca62831faeea0bfae6cdb0b4d4e4abb10abfa80a4b60566d`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_what_the_platform_does_not_take_is_an_invalid_request_never_ignored` | 3 passed | 3 not_live |

## cadsr-access

**Provide access for CDE Match and lists of values**

Platform requirement/operation: **C-6; OP-M01; OP-C13**.
Specification requirements: `match_data_elements-1`, `list_contexts-1`, `harmonize_data_dictionary-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-5966334217).

**Observation.** Anonymous calls are recorded 401. The first credential was issued for caDSR staging only; protected staging attempts were recorded as 401 on 24 November 2026 (https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7139797516; direct HTTP, not an MCP acceptance run); the cause was not inferred. On 25 November 2026 a collaborator's MCP run (unified stdio client; [#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7176019142)) recorded returned staging CDE Match matches for three observations, `MAP-07.match`, `MAP-07.dictionary` and `BASE-04.program-b`; that is not proof that every matching operation succeeds. Whether that run held a credential, and which, is unknown, so it does not show that the earlier credential was restored, explain the 401s, or establish lists-of-values, contexts or AI Engine access. On 2 December 2026 the same collaborator's MCP run recorded five staging CDE Match, five vmMatch and two Form API OK observations, with overlapping groups ([counts, IDs and limits](collaborator-2026-12-02.md)); its server version and credential identity are unknown, and it records no lists-of-values call. The issued credential's separate 5 December direct-HTTP request still returned 401 ([#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7432534180)). On 10 December 2026 the reactivated staging credential returned 200 for MCP CDE Match (three matches) and direct GET `/rad/NCILovAPI/1.0/api/v1/context_names` (54 names). Both the legacy `getContextNames` path and `v1/getContextNames` returned 404. [#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7598102512) records the exact calls. The sanitized recording drives an offline MCP test. On 15 December 2026 at 15:44 EST, [anonymous production probes](https://github.com/CBIIT/nci-sip-mcp/issues/921#issuecomment-7749248002) returned 404 for the legacy `getContextNames` route and 401 for `v1/context_names`. On 28 December 2026 (UTC) `list_contexts` with a newly issued credential returned 54 contexts from production v1. On 29 December (UTC) direct production requests with it returned 200 for `DataElement/2436860` and `Form/5406471` ([#1380](https://github.com/CBIIT/nci-sip-mcp/issues/1380#issuecomment-8169663743)) and for CDE Match. The form had returned 401 anonymously on 21 December, the data element 401 on 22 December with the earlier credential. Staging was not reached in these checks, so whether it accepts this credential is unknown. The unrelated-input CDE Match case still returns a malformed-match error (#639). Credentialed fixture answers follow published contracts and are crafted. Live matching and harmonization measurements returned upstream errors. The 25 October 2026 Engine evaluation could not find its contract in the sources then reviewed. The [updated Engine evaluation dated 6 December 2026](cadsr-ai-engine.md) records the separately published Basic Auth contract, anonymous operation refusals and the 3 December credentialed staging refusal, and that production listed the Engine's variants with a credential on 29 December (UTC). That does not establish authorized matching or parity with Match 2.0. On 21 December 2026, [production probes (#1380)](https://github.com/CBIIT/nci-sip-mcp/issues/1380) returned HTTP 401 for anonymous DataElement and Form-by-ID reads. The separate production DataElement probe with the staging credential also returned 401. Anonymous vmMatch returned 200. These are dated responses, not a provider access policy.

**Reproduction.** Repeat the recorded anonymous requests; after access is provided, re-record with an environment-supplied credential and never write its value to evidence.

**Expected.** Restore or verify authorized access for this project's staging credential, or provide a documented public tier, with a stable access policy.

**Impact.** The issued credential worked for the two recorded staging operations on 10 December; the newly issued one worked for the production requests of 28 and 29 December. This does not establish access to other lists of values or a stable access policy.

**Workaround.** Use `/NCILovAPI/1.0/api/v1/context_names` for `list_contexts` on staging and production. Offline fixtures and the dated live observations are separate evidence.

**Acceptance criteria.** Authorized requests return real identities, scores/rules and contexts that pass the same assertions; unauthorized requests fail explicitly and credentials reach only the intended origin.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr/cde-match-refused-object.json](../../acceptance/fixtures/recorded/cadsr/cde-match-refused-object.json) — recorded on 2026-10-03; POST cadsr /NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch; SHA-256 `ed6330ea604fc467f0c1dcf26584c4c8ac4f672d700b09a459ed5a14fa99731a`.
- [acceptance/fixtures/recorded/cadsr/context-names-refused.json](../../acceptance/fixtures/recorded/cadsr/context-names-refused.json) — recorded on 2026-10-03; GET cadsr /NCILovAPI/1.0/api/getContextNames; SHA-256 `8bf9285e06a75a9b417aafbb1f38218f018d170bb154c4890455d422d2dc3bce`.
- [acceptance/fixtures/recorded/cadsr-contracts/cde-match.json](../../acceptance/fixtures/recorded/cadsr-contracts/cde-match.json) — recorded on 2026-10-03; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `1086ef480d7afa2137b9ad67ce45a07a63ba85e3ec44769c008d4556110941b6`.
- [acceptance/fixtures/recorded/cadsr-contracts/lists-of-values.json](../../acceptance/fixtures/recorded/cadsr-contracts/lists-of-values.json) — recorded on 2026-10-03; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `0cf8fa218acbfb7ff47c2861cae4edcb0e04d21d434432e4e9eff7b9ebe1fdc8`.
- [docs/evidence/phase-5/benchmark-live.json](../../docs/evidence/phase-5/benchmark-live.json) — measurement report; SHA-256 `7c55e576784413ca805d45c9a71e5fefd524188197f1216277958676102dfbbb`.
- [docs/upstream/collaborator-2026-12-02.md](../../docs/upstream/collaborator-2026-12-02.md) — document; SHA-256 `d324b76afff8e6be3743d0d5627ab9bef7120366d435bd6dcb90edd7632be0eb`.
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

**Observation.** CDE Match's contract declares one object, but the issue reports a successful array request in September. Both request forms, recorded without a credential on 3 October 2026, got 401. On 29 December 2026 (UTC), with a credential, production returned 200 for both. The object form returned matches. The array form returned a null entity, no matches and `numberOfMatches: 0`, so it was accepted without an error and matched nothing. vmMatch's published header descriptions conflict with its recorded Restricted/match wire form. Recorded crosswalkCode=NA is interpreted as no crosswalk, pending confirmation.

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

## cadsr-match-count

**State what numberOfMatches counts in CDE Match**

Platform requirement/operation: **OP-M01**.
Specification requirements: `match_data_elements-1`, `harmonize_data_dictionary-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/1461).

**Observation.** The contract describes numberOfMatches only as "number of Matches" and matchLimit as "Maximum number of matches returned". It does not say whether the number is counted before or after the filter headers and matchLimit. No successful CDE Match reply that shows how the two numbers relate is recorded in this repository, and no wrong reply was seen. The five recorded vmMatch groups agree with their number. The project's [comment of 29 December 2026](https://github.com/CBIIT/nci-sip-mcp/issues/1461#issuecomment-8169663303) records what production did, not a statement by caDSR: "Observed on 29 December 2026 (UTC) against production: for the same entity with `matchLimit` 1, 10 and 100, `numberOfMatches` was 1, 10 and 100 and always equal to the rows sent. It counts the rows returned after the limit, not the candidates found. With `workflowStatus: RELEASED` the limit applies after the filter."

**Reproduction.** With approved access, send one entity with different values of matchLimit, with and without a filter header, and compare numberOfMatches with the number of rows, as the linked issue shows.

**Expected.** State what numberOfMatches counts when more matches exist than matchLimit allows and when filters are set, whether the service has a maximum of its own, and whether more rows than announced can come.

**Impact.** The contract has no paging parameter. If the numbers differ without an explanation, a client cannot tell a complete answer from a cut one.

**Workaround.** match_data_elements, match_value_meanings and harmonize_data_dictionary return the rows with a warning that names both numbers when fewer rows arrive than both the announced number and our matchLimit, or more than announced. Announced matches without any row are upstream_unavailable naming the number.

**Acceptance criteria.** The meaning is answered in the linked issue and recorded here, and the warning is adjusted if needed.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/cadsr-contracts/cde-match.json](../../acceptance/fixtures/recorded/cadsr-contracts/cde-match.json) — recorded on 2026-10-03; GET cadsr-contracts /pub.swagger:getSwaggerJsonDoc; SHA-256 `1086ef480d7afa2137b9ad67ce45a07a63ba85e3ec44769c008d4556110941b6`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_data_element_matches_are_scored_and_rule_attributed_as_the_platform_says` | 1 passed | 1 not_live |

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
- [acceptance/request-forms/cadsr.md](../../acceptance/request-forms/cadsr.md) — document; SHA-256 `84eb4a3aaa1b905ffb606204153cb88ff385a1ea957d3140be5a33a78dad5890`.
- [spec/tools.yaml](../../spec/tools.yaml) — document; SHA-256 `542345dcc2319219ece5229152765c7989b0166784720d2d539405f10bbc9d15`.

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

Platform requirement/operation: **OP-C12**.
Specification requirements: `get_form-1`, `X-15`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42#issuecomment-6011947240).

**Observation.** The historical anonymous v2 recording is RETIRED ARCHIVED; v1 access and discovery limitations are recorded in the issue. The [21 December 2026 anonymous production Form-by-ID probe (#1380)](https://github.com/CBIIT/nci-sip-mcp/issues/1380) returned 401. The recorded unknown form is HTTP 200, form=null, type E, indistinguishable from a genuine failure using that exact shape.

**Reproduction.** Inspect the recorded v2 Form/5406471 and Form/99999999 responses. With authorized access, obtain a released public form identifier or a documented keyword discovery route.

**Expected.** Provide a released test form, document Form/query's supported identifiers and optional keyword search, and distinguish absence from internal failure using 404 or a machine-readable absence code.

**Impact.** Released-form behavior lacks a public example; identical absence/error shapes cannot be classified perfectly.

**Workaround.** Preserve retired status; accept identifiers only; interpret only the approved validated-id HTTP-200/null-form/type-E shape as not_found. Other errors use X-15.

**Acceptance criteria.** Released and retired fixtures preserve their real statuses/modules; unknown IDs are distinct from failures.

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
- [acceptance/request-forms/cadsr.md](../../acceptance/request-forms/cadsr.md) — document; SHA-256 `84eb4a3aaa1b905ffb606204153cb88ff385a1ea957d3140be5a33a78dad5890`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_cadsr.py::test_a_capability_the_platform_lacks_is_unavailable_never_empty` | 4 passed | 4 not_live |
