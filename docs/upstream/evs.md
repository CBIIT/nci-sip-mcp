# EVS upstream requirements

Generated from [catalogue.yaml](catalogue.yaml). Read the [evidence boundary](README.md) first.

## evs-status-metadata

**Explain DEFAULT and active versus current status semantics**

Platform requirement/operation: **OP-E01; OP-E05; OP-E12**.
Specification requirements: `resolve_retired_code-2`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/380).

**Observation.** On 26 October 2026 the pinned conceptStatuses endpoint omitted DEFAULT; recorded C4817 supplies DEFAULT. Newly recorded C65159 supplies Obsolete_Concept and active true. Compact descendants supply no active/status. The fact audit's copied-name/retired-code observation is context for deferred alignment work, not a new cross-system comparison.

**Reproduction.** GET /api/v1/metadata/ncit_26.09d/conceptStatuses and the linked pinned concept/descendant requests anonymously.

**Expected.** Explain why DEFAULT is absent from the status catalogue, whether active includes obsolete concepts, and which upstream field establishes currentness.

**Impact.** A caller treating active as current or the metadata list as exhaustive can misclassify concepts.

**Workaround.** Preserve returned active/status exactly; do not inject DEFAULT into metadata or infer currentness from status or copied names.

**Acceptance criteria.** Published metadata and documentation explain every supplied concept status and active/current semantics; compact entries remain unclassified unless separately read.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/evs/concept-statuses.json](../../acceptance/fixtures/recorded/evs/concept-statuses.json) — recorded on 2026-10-26; GET evs /api/v1/metadata/ncit_26.09d/conceptStatuses; SHA-256 `7f9ef58e448394c6216a7346165837f7782517f0d3b488c037a801cf9a047c05`.
- [acceptance/fixtures/recorded/evs/concepts/C4817.json](../../acceptance/fixtures/recorded/evs/concepts/C4817.json) — recorded on 2026-10-02; GET evs /api/v1/concept/ncit_26.09d/C4817; SHA-256 `27dd97c30a3be2c984f609c08c986169a6e1fbf6e5adc765a0c079b9ffe2cebb`.
- [acceptance/fixtures/recorded/evs/concepts/C65159.json](../../acceptance/fixtures/recorded/evs/concepts/C65159.json) — recorded on 2026-10-26; GET evs /api/v1/concept/ncit_26.09d/C65159; SHA-256 `3940060461ac01a346ec135c91f8ec9771df1dea6c56d1f97d1284779a036785`.
- [acceptance/fixtures/recorded/evs/descendants-c4817-level-2.json](../../acceptance/fixtures/recorded/evs/descendants-c4817-level-2.json) — recorded on 2026-10-03; GET evs /api/v1/concept/ncit_26.09d/C4817/descendants; SHA-256 `b2e014a84312e4ca4d5bc55ca661b8e060303a0abcca2ab4280c8dcf052d5889`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_evs.py::test_an_active_code_is_active_with_its_status_and_no_replacement` | 1 passed | 1 not_live |

## evs-polarity

**Publish stable relationship polarity by code**

Platform requirement/operation: **E-4; OP-E02**.
Specification requirements: `get_concept_neighborhood-2`, `list_relationships-2`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** The catalogue exposes relationship codes and names; the exclusion scenario deliberately gives misleading names. That crafted scenario is a regression probe, not an observed production mislabelling.

**Reproduction.** Read the pinned role catalogue (OP-E02); run the traversal/exclusions scenario, crafted in memory by traversal_exclusions in acceptance/src/nci_sip_acceptance/craft.py, to distinguish classification by code from name matching.

**Expected.** Publish a versioned machine-readable exclusion/polarity classification keyed by stable relationship code.

**Impact.** A name-based inference can include excluded concepts in a cohort.

**Workaround.** Use the configured exclusion code set; fail closed if the release catalogue lacks a required code.

**Acceptance criteria.** Renaming a relationship does not change polarity; positive and negative fixtures produce the same code-based classification as the published catalogue.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/evs/roles.json](../../acceptance/fixtures/recorded/evs/roles.json) — recorded on 2026-10-02; GET evs /api/v1/metadata/ncit_26.09d/roles; SHA-256 `45df4a71fc5d3fcf0c4d818faac07223b1054de7ca568d8044b974d70bf4c593`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_evs.py::test_polarity_follows_the_relationship_code_not_its_name` | 1 passed | 1 not_live |
| `acceptance/tests/test_evs.py::test_a_relationship_s_polarity_follows_its_code_not_its_name` | 1 passed | 1 not_live |

## evs-semantic

**Platform semantic retrieval and local-index retirement**

Platform requirement/operation: **E-9**.
Specification requirements: `search_concepts-3`, `search_concepts-5`, `search_concepts-8`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** The furnished implementation performs embedding semantic/hybrid retrieval locally. The EVS team's response relayed on 8 October 2026 confirms that /search type controls lexical matching, while structured and ontology/relationship-aware retrieval, including SPARQL, are also available. Graph semantics do not establish an equivalent embedding-ranked operation; see team-responses-2026-10-08.md.

**Reproduction.** Compare lexical OP-E08 with semantic/hybrid search using an activated full index and then without an index; use the recorded full-corpus evaluation, not fixture timing, for quality floors.

**Expected.** Provide release-addressable semantic/hybrid results, scores, paging, provenance and declared ranking behavior.

**Impact.** Operators currently distribute an embedding model and full index and maintain release compatibility.

**Workaround.** Keep the local index; refuse missing or mismatched builds rather than substituting lexical results.

**Acceptance criteria.** Before retiring the local index, the replacement passes the tool contracts and full-corpus quality and latency evaluation on the same queries and release; sample-only scores cannot justify retirement.

Evidence (linked request/response files retain their original form):

- [docs/retrieval-evaluation.md](../../docs/retrieval-evaluation.md) — document; SHA-256 `285a131c542dce0db8ea27aaddc174d9b044508d6a8af66210f09ee725c52507`.
- [acceptance/request-forms/evs.md](../../acceptance/request-forms/evs.md) — document; SHA-256 `2eaff1cc0837981beb668374f645f84a9722558a827d0f5e06068cddd2a05c91`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_evs.py::test_index_search_returns_scored_indexed_concepts_and_the_named_one_first_page` | 2 passed | 2 not_live |
| `acceptance/tests/test_evs.py::test_an_index_search_for_another_release_fails_closed` | 2 passed | 2 not_live |
| `acceptance/tests/test_evs.py::test_an_index_mode_without_an_index_is_unavailable` | 2 passed | 2 not_live |

## evs-retired

**Consistent active and retired search filters**

Platform requirement/operation: **OP-E08; A8.3; A9.3**.
Specification requirements: `search_concepts-6`, `search_concepts-7`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** The issue records DEFAULT and true rejected by conceptStatus (400), and Retired_Concept accepted but ignored for GO. The retained recordings cover NCIt retired-only and the unfiltered GO baseline, not those failed probes.

**Reproduction.** Compare GO obsolete search with conceptStatus omitted, Retired_Concept, and the listing's retiredStatusValue=true; try DEFAULT for NCIt. These are the issue's 2 October observations, not newly executed probes.

**Expected.** An active filter or DEFAULT selection, plus retired-only selection using each terminology's documented status value.

**Impact.** An exclude-retired request cannot be served, and retired-only is unavailable for affected non-NCIt terminologies.

**Workaround.** Offer include/only, never exclude; refuse retired-only where the status cannot be selected.

**Acceptance criteria.** Active-only omits every retired result; retired-only returns no active result across NCIt and GO, with correct totals and continuation pages.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/evs/search-retired-only.json](../../acceptance/fixtures/recorded/evs/search-retired-only.json) — recorded on 2026-10-02; GET evs /api/v1/concept/ncit_26.09d/search; SHA-256 `1e569d7ee583f4380676ded15a80ace6e2b11e75a2a001131719ed0e10eecbef`.
- [acceptance/fixtures/recorded/evs/search-go-obsolete.json](../../acceptance/fixtures/recorded/evs/search-go-obsolete.json) — recorded on 2026-10-02; GET evs /api/v1/concept/go_2026-07-26/search; SHA-256 `1268b848cb84608b235a4082186ca4ec723c5b0f944da9b4a5213ac950b105e8`.
- [acceptance/fixtures/recorded/evs/terminologies.json](../../acceptance/fixtures/recorded/evs/terminologies.json) — recorded on 2026-10-02; GET evs /api/v1/metadata/terminologies; SHA-256 `ba9c019d97d677bdf68dee2f119f62047d6448f715ec4b3157fb9c59e1b7fe4e`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_evs.py::test_retired_only_returns_the_retired_concepts_alone` | 1 passed | 1 not_live |
| `acceptance/tests/test_evs.py::test_retired_only_where_the_status_is_none_the_search_selects_is_invalid` | 1 passed | 1 not_live |

## evs-licence

**Carry upstream licence text with concepts and maps**

Platform requirement/operation: **OP-E05; OP-E20; A7.3; X-19**.
Specification requirements: `X-19`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** The listing supplies metadata.licenseText; content does not consistently carry it. license/attributed is a crafted future answer, not proof of a served capability.

**Reproduction.** Compare the licensed terminology listing with a concept/map response; exercise license/attributed for the requested passthrough shape.

**Expected.** Include upstream licence and attribution text per concept/map, or once per response with an unambiguous association.

**Impact.** Clients reading content alone cannot receive the terms supplied only by a separate listing.

**Workaround.** Pass through text actually retrieved; the MCP server maintains no licence text of its own and does not invent it.

**Acceptance criteria.** Every affected content response delivers the platform's exact text through the tool unchanged, without exposing a licence credential.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/evs/terminologies.json](../../acceptance/fixtures/recorded/evs/terminologies.json) — recorded on 2026-10-02; GET evs /api/v1/metadata/terminologies; SHA-256 `ba9c019d97d677bdf68dee2f119f62047d6448f715ec4b3157fb9c59e1b7fe4e`.
- [acceptance/request-forms/evs.md](../../acceptance/request-forms/evs.md) — document; SHA-256 `2eaff1cc0837981beb668374f645f84a9722558a827d0f5e06068cddd2a05c91`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_crosscutting.py::test_licence_text_the_platform_gives_with_an_item_is_passed_through_unchanged` | 4 passed | 4 not_live |

## evs-pinned-forms

**Address subset, mapset and FHIR content states explicitly**

Platform requirement/operation: **OP-E06; OP-E23; OP-E24; OP-E25; OP-F05**.
Specification requirements: `X-1`, `X-2`, `X-3`, `expand_value_set-1`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** The request register records the missing pinned subset path and rejected FHIR system-version form; mapsets have heterogeneous versions, not uniformly NCIt releases.

**Reproduction.** Use the register's served and prescribed forms side by side, including an unavailable release; preserve mapset-specific version semantics.

**Expected.** Document and serve explicit content-state selection and report the selected state in each payload.

**Impact.** Unpinned operations cannot retrieve an older requested state after the platform moves.

**Workaround.** The approved unpinned fallback verifies the payload's reported release and fails on mismatch; a mapset's own version is never relabelled as a verified NCIt release.

**Acceptance criteria.** Known pins return that exact state, unknown pins fail closed, and mixed or missing identities cannot masquerade as the requested release.

Evidence (linked request/response files retain their original form):

- [acceptance/request-forms/evs.md](../../acceptance/request-forms/evs.md) — document; SHA-256 `2eaff1cc0837981beb668374f645f84a9722558a827d0f5e06068cddd2a05c91`.
- [acceptance/fixtures/crafted/OP-E06/subset-gdc.json](../../acceptance/fixtures/crafted/OP-E06/subset-gdc.json) — crafted; GET evs /api/v1/subset/ncit_26.09d/C177537; SHA-256 `4a2ad1a01962939f03d09147f91a0ca446717df1e72bbf08eb35b1afb06620ae`.
- [acceptance/fixtures/crafted/OP-F05/expand-c85492.json](../../acceptance/fixtures/crafted/OP-F05/expand-c85492.json) — crafted; GET evs-fhir /ValueSet/$expand; SHA-256 `007f987080252d9294440a22f54c3cc4a21dc3879bed70f412da4f337ccb533c`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_evs.py::test_count_and_offset_select_the_members_and_total_counts_them_all` | 3 passed | 3 not_live |
| `acceptance/tests/test_cross_domain.py::test_a_gdc_value_resolves_through_the_mapset_its_source_names` | 1 passed | 1 not_live |

## evs-inactive-expansion

**Define inactive membership, expansion paging and text filtering**

Platform requirement/operation: **OP-F05; A8.3; A9.5**.
Specification requirements: `expand_value_set-1`, `expand_value_set-2`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/42).

**Observation.** The recorded expansion ignores count, offset and activeOnly. Whether production ever emits inactive members marked contains.inactive remains unknown; valueset/inactive-members crafts that case. The retained 4 December 2026 summary records a declared word-prefix text filter but 534 of 534 C85492 members returned with filter=method, although only 63 displays contain that word. Its filtered HTTP body was not located by filename searches under the cited evidence directory; other filenames and archives were not searched. The linked summary labels those counts as a transcription, not a recomputation. Two small 6 December reads independently returned HTTP 200, release 26.11e, total 534 and 534 members for both method and an unmatched sentinel filter; their member arrays are identical. The new response JSON values and original body hashes are retained separately from the 4 December report.

**Reproduction.** Compare count/offset/activeOnly and ask for an inactive-member example. For text filtering, compare the linked method and unmatched-sentinel requests on C85492 with the declared TerminologyCapabilities semantics; distinguish the retained 4 December summary from the new 6 December response bodies.

**Expected.** State whether inactive members are returned, mark them explicitly, and honor declared pagination and text-filter semantics or explicitly reject unsupported controls.

**Impact.** Live evidence cannot currently demonstrate inactive filtering; full expansions require local slicing, and a declared text filter returns unfiltered members in the measured C85492 requests.

**Workaround.** Filter only members marked inactive and slice the retrieved expansion locally as the existing specification permits; never issue one lookup per member. The MCP exposes no text-filter argument, and no local text-filter implementation is added. The frozen Phase 5 tests cover count/offset and inactive membership, not this additional filter observation.

**Acceptance criteria.** A provided inactive-member example is excluded by activeOnly and included otherwise, with consistent totals/pages and bounded request counts. A declared text filter selects matching members, an unmatched sentinel returns none, and unsupported controls are explicit failures rather than unfiltered successes.

Evidence (linked request/response files retain their original form):

- [acceptance/fixtures/recorded/evs-fhir/expand-c85492.json](../../acceptance/fixtures/recorded/evs-fhir/expand-c85492.json) — recorded on 2026-10-02; GET evs-fhir /ValueSet/$expand; SHA-256 `836a85af27adff039bc0ba948313dc3e62f31ff9aca3d03ec2091f0331bd840e`.
- [acceptance/request-forms/evs.md](../../acceptance/request-forms/evs.md) — document; SHA-256 `2eaff1cc0837981beb668374f645f84a9722558a827d0f5e06068cddd2a05c91`.
- [docs/evidence/upstream/evs-fhir-filter.json](../../docs/evidence/upstream/evs-fhir-filter.json) — dated upstream observation summary; SHA-256 `13c713fa68f0cec9edd72f78971c8f1b4c93fbd919dd4f75b0c695337a49ebe6`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_evs.py::test_active_only_leaves_out_the_members_marked_inactive` | 3 passed | 3 not_live |
| `acceptance/tests/test_evs.py::test_count_and_offset_select_the_members_and_total_counts_them_all` | 3 passed | 3 not_live |

## evs-release-retention

**Define release retention and advance withdrawal notice**

Platform requirement/operation: **A3.8.1; OP-E05**.
Specification requirements: `X-2`, `X-3`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/702#issuecomment-7445101050).

**Observation.** The original 3 December 2026 terminology listing exposes metadata.maxVersions: 3 on the three served NCIt rows, but 1 on each of six served hl7v30 rows. A projection and counts from those original rows are retained in the linked summary. Inference: maxVersions alone is not a retention guarantee; confirm its scope and exceptions against EVS's published field semantics. The reviewed listing supplies neither a retention period nor an advance withdrawal notice; this is not an exhaustive search of every EVS policy document.

**Reproduction.** Read /api/v1/metadata/terminologies, group rows by terminology, and compare the served counts with each row's metadata.maxVersions; use the retained dated rows rather than assuming today's listing is identical.

**Expected.** Publish the scope and meaning of maxVersions, retention periods and exceptions, and a machine-readable advance withdrawal schedule for release-pinned callers.

**Impact.** Callers cannot plan how long a pinned release will remain available from a count that differs from the served inventory.

**Workaround.** Use the served release listing and fail closed when an explicit or session-held release disappears; do not infer a retention window or switch a pin to a newer release. The linked frozen Phase 5 test guards unavailable-release refusal, not an upstream retention promise.

**Acceptance criteria.** Published retention semantics explain the NCIt and hl7v30 inventories; withdrawal notices name affected releases and effective dates before removal, and unserved pins remain explicit failures.

Evidence (linked request/response files retain their original form):

- [docs/evidence/upstream/evs-retention.json](../../docs/evidence/upstream/evs-retention.json) — dated upstream observation summary; SHA-256 `e07fec902f3d3ff9b4253eebe3b4a16e6145b07d32eb2a0a40f0c95636c0a008`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_crosscutting.py::test_a_release_the_platform_does_not_serve_fails_closed` | 15 passed | 15 not_live |

## evs-unknown-search-filters

**Distinguish unknown search filters from genuine no-match results**

Platform requirement/operation: **OP-E08; A2.5; X-15**.
Specification requirements: `search_concepts-1`, `search_concepts-9`, `search_concepts-10`, `X-4`.
Source discussion: [issue evidence](https://github.com/CBIIT/nci-sip-mcp/issues/702#issuecomment-7445101050).

**Observation.** Original 5 December 2026 requests to ncit_26.11e search returned HTTP 200 and total 0 for property UNII, property fda_unii_code and subset C99999999. Positive controls FDA_UNII_Code with value R16CO5Y76E and subset C157225 with term acetylation each returned total 1. The exact response bodies and hashes are retained in the linked summary. These unknown filter values are not the separate ignored-unknown-query-parameter observation. The owner already required release-specific property validation in #294 comment 7427508800; this record adds no new server or subset-validation rule.

**Reproduction.** Repeat the linked property/value and term/subset requests against the same pinned release, comparing unknown values and exact-case positive controls; inspect status and total, not only whether concepts are absent.

**Expected.** Reject an unknown property or subset explicitly, while preserving a genuine empty success for a known filter whose value or query has no match; publish case-sensitive names and codes.

**Impact.** A caller cannot distinguish a misspelled or unknown filter from an actual absence of matching concepts using HTTP 200 and total 0 alone.

**Workaround.** The current MCP reads EVS's release-specific property catalogue and rejects unknown properties before search, without retaining its own catalogue (content._property_catalog). Consult EVS metadata for direct calls; no local subset catalogue or replacement search is built. The linked frozen Phase 5 test covers lexical page/result shape and predates the property-filter regression checks.

**Acceptance criteria.** Unknown properties, wrong-case property names and unknown subsets produce documented invalid-request results; known filters with no match remain empty successes with truthful provenance.

Evidence (linked request/response files retain their original form):

- [docs/evidence/upstream/evs-unknown-filters.json](../../docs/evidence/upstream/evs-unknown-filters.json) — dated upstream observation summary; SHA-256 `465a210f41302a37065871b8e78ce9682124270fd5a13a077f17446b6c9fb910`.

| Affected test function | Fixture | Live |
|---|---|---|
| `acceptance/tests/test_evs.py::test_lexical_search_returns_the_platform_s_matches_in_its_order_a_page_at_a_time` | 1 passed | 1 not_live |
