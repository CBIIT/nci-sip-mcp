# Change log of the specification and the acceptance suite

The NCI SI MCP project coordinator is the code owner of `spec/` and `acceptance/`.

From the furnished tag, every change to `spec/` or to the suite is an entry here with three
things: the change, the requirement it serves, and its approval reference, the written approval of
the branch chief or a delegate ([spec/acceptance.md](../spec/acceptance.md)). Each approved
release of the suite has its digest in [approved.yaml](approved.yaml); a report from any other
tree renders MODIFIED.

## Unreleased: before the furnished tag

Changes until then are development under the plan and need no approval reference. The suite is
under construction: the per-tool tests, the protocol gates, the prompts and resources, and the
fixture set pinned to NCIt 26.09d.

- Review of 29 December 2026 (A5.4): clarify that API wait refusals and overloads (A5.10)
  return errors rather than partial walks on deadline expiry. No fixture change.
- Review of 29 December 2026 (A5.10, X-16): allow eight upstream requests in flight per
  API group. Start at the full configured rate; after a pause double the allowance from
  one each second by elapsed time, or reopen immediately if unset. Preserve the overload
  on a later rate refusal or deadline expiry. An eligible retry may wait up to two seconds
  with a deadline or 60 seconds without one. The existing X-16 fixture check is unchanged.
- Review of 29 December 2026 (A5.10, A5.11, X-16, get_concept_neighborhood-5): rates,
  pauses and session caps apply per server. Bound each overload pause at 180 seconds and
  give whole-second retry guidance. Controlled providers read the timeout at admission.
  Give each traversal attempt-count case a fresh server even within a shared remote scenario,
  so a preceding overload cannot suppress its requests. The assertions are unchanged.
- Owner decision of 29 December 2026 (#1481, #1482; A5.10, A5.11, X-16): share API starts
  and overload pauses across callers, superseding the single-request X-16 wording below.
  Cap governed session openings per verified principal. Controlled exchanges refresh their
  timeout after a wait. The existing X-16 retry check remains; offline tests cover sharing.
- Review of 29 December 2026 (#1478): fixture-only checks for get_data_element-2 pin
  question matches to their eligible version and exclude other IDs from ambiguity. X-3
  now also checks an off-page member conflict with a matching ValueSet. Recordings unchanged.
- Review of 29 December 2026 (A7.6): a resource URI of more than 2,048 characters is an invalid request, and
  a refusal repeats at most 256 characters of a name the caller chose. No existing check changes.
- Review of 28 December 2026 (resolve_release): channel is optional and absent for a terminology whose
  releases EVS does not tag; such a terminology resolves to its sole latest release. No existing
  check changes.
- Review of 28 December 2026 (X-17): a concept can appear twice when the order at EVS changes between
  two pages of a search. No existing check changes.
- Review of 28 December 2026 (X-16): the wait after a 429 covers the request that received it, not the
  endpoint for all callers. No existing check changes.
- Review of 28 December 2026 (M5.1): the CRDC alignment prompt says what to do with a conceptCode that
  joins several codes. No existing check changes.
- Review of 28 December 2026 (A4.1): the node record and resolve_retired_code name the leaf flag that
  the concept record already carries. No existing check changes.
- Review of 26 December 2026 (match_data_elements, harmonize_data_dictionary): a comma in filters.context
  is invalid_request, because the platform reads several contexts. No existing check changes.
- Review of 26 December 2026 (A4.2): the traversal record names the platform's mark that a parent link
  is defining, where it gives one. No existing check changes.
- Review of 26 December 2026 (A5.5): the truncation record says what perKind does not cover, relations of
  a concept that another kind's bound dropped. No existing check changes.
- Review of 26 December 2026 (A7.7, A8.2, A9.1): descriptions say that the name of a commons must match
  exactly, that an empty hierarchy can mean a retired concept and that a list the registry leaves out is
  an empty list; three prompts say what to do on release_mismatch. No existing check changes.
- Review of 26 December 2026 (X-20): the specification states the default of includeNegative of
  get_concept_neighborhood, false as served. The check of left-out arguments now covers it.
- Review of 26 December 2026 (X-20): the error details name candidates, which an ambiguous permissible
  value already carries. No existing check changes.
- Review of 26 December 2026 (get_concept_for_permissible_value-4): a derivation names the begin and end
  date the platform gives the permissible value. No existing check changes.
- Review of 26 December 2026 (A4.2): the traversal record names the group the platform assigns a
  relationship to, where it gives one. No existing check changes.
- Review of 26 December 2026 (get_concept_neighborhood): an assertion the platform lists at both of its
  concepts is one edge. The specification says so; no existing check changes.
- Review of 26 December 2026 (A8.1): expand_cohort returns the active flag and status of the concept
  asked about, and the cohort check asks for the flag. An answer without it no longer passes.
- Review of 26 December 2026 (A9.1): code-map and stored values carry the platform's begin and end date,
  and the get_code_map and resolve_stored_value checks compare them. An answer without them no longer passes.
- Review of 26 December 2026 (M3.2): a null in place of a list counts as if the platform had left
  the list out; any other value there that is no list is a platform failure. No recorded reply has
  either form; existing fixture outcomes stay unchanged.
- #1463 (A5.7): a role or association without a usable type is refused as a malformed upstream
  reply instead of being named after its edge type. No recorded relation lacks a type; existing
  fixture outcomes stay unchanged.
- #1383 R4 (A6.5): allow one automatic retry for eligible GET or Shared SI SELECT failures;
  do not replay CDE Match or vmMatch POSTs. Preserve deadline, attempt accounting and upstream
  error status. [Decision](https://github.com/CBIIT/nci-sip-mcp/issues/1383#issuecomment-7926097602).
- #1383 R1 (A5.2, A5.3, A5.4): a tool call shares the existing 200-attempt ceiling across
  origins and nested work. Deadline and local request bounds retain precedence. No caller
  input changes. [Decision](https://github.com/CBIIT/nci-sip-mcp/issues/1383#issuecomment-7926097602).
- #867 (`search_concepts-12`): refuse EVS pages whose reported filters are missing, malformed
  or different, including empty pages and continuations. [Owner decision](https://github.com/CBIIT/nci-sip-mcp/issues/867#issuecomment-7779981078);
  [NCIt 26.11e property-code and name recordings](https://github.com/CBIIT/nci-sip-mcp/issues/867#issuecomment-7920199302).
  Core MCP tests cover missing, unreadable and different echoes. One crafted continuation
  reports a different subset and must be refused; existing fixture outcomes stay unchanged.
- #1023 (`get_concept_for_permissible_value-4`): require caDSR derivation groups on both
  successful result shapes without resolving qualifiers. [Owner decision 7779984179](https://github.com/CBIIT/nci-sip-mcp/issues/1023#issuecomment-7779984179).
  The new crafted scenario is expected to pass; existing outcomes stay unchanged.
- #294 (search_concepts-9/-10/-11, X-7, X-17, X-24, P-11): scalar property/propertyValue
  and NCIt subset selectors extend lexical/typeahead search, with query optional only for a
  complete property pair. Every property call checks the pinned EVS catalogue without caching
  it; unknown/case-mismatched names and indexed filter combinations are refused with the
  owner-approved guidance. Search sourceUri deliberately becomes the actual requested page
  for filtered and unfiltered calls. Nine selected read-only requests were recorded unchanged
  on 2026-12-04 against ncit_26.09d; no older recording was refreshed and the manifest recorder
  remains disabled. Property alone and the mapset-list, REST subset-member and full-history
  features are named not_offered. Owner decisions
  [7426142847](https://github.com/CBIIT/nci-sip-mcp/issues/294#issuecomment-7426142847) through
  [7427548351](https://github.com/CBIIT/nci-sip-mcp/issues/294#issuecomment-7427548351), and
  per-request recording authorization [7418019735](https://github.com/CBIIT/nci-sip-mcp/issues/649#issuecomment-7418019735).
  Existing passed outcomes are retained; new cases are expected to pass. The issue stays open
  for the separate owner test plan and re-evaluation; this change enables no live workflow.
- #407 (A5.2, A5.3, A7.5): the furnished server's upstream launcher retains proxy refusal
  and now shares the server's refusal of every 3xx, including same-origin redirects. Local
  receiver tests cover the launcher and the server's JSON/match/export paths; the independent
  controlled provider and managed MCP HTTP transport are unchanged. No fixture content or
  expected outcome is changed.
- #540 (A4.1, X-7, P-9): upstream item provenance must report the declared execution mode,
  `fixture` or `live`; discovery and registry-resource checks enforce the exact value and
  reject the opposite mode. Index provenance and other source/origin fields are unchanged.
  The registry resource's stated mapping retains its source while its summary distinguishes
  the two modes; the general provenance enum already includes fixture. Owner decisions
  [A](https://github.com/CBIIT/nci-sip-mcp/issues/540#issuecomment-7417918263) and
  [A1](https://github.com/CBIIT/nci-sip-mcp/issues/540#issuecomment-7422829603).
  No fixture content, static suite version or intended fixture outcome changes.
- #465 (explicit controlled transport): `ControlledHttpPolicy` binds direct verified-TLS HTTP
  to immutable exact grants, shared presend leases, framed progress receipts and sanitized
  failure-preserving cleanup (A5.2, A6.4, A7.5). Owned-loopback TLS and registered-child tests
  also run through the mutation runner's copied-source environment; no furnished caller or
  live access is activated. Contemporary red/green and review evidence remains on #465.
- #474 (guarded entry accounting): the opt-in entry handshake finishes ledger admission
  before core entry accounting and retains uncertain entry receipts conservatively. Existing
  callable providers and unconfigured transport remain unchanged; furnished caller adoption
  is separate. Historical red/green evidence remains on #465; the complete HTTP provider
  remains pending #465. Prerequisite completion and review evidence is recorded on #474.
- #453 (§5 recorded-run provenance): selected-environment stdio benchmarking reuses the managed
  policy/isolated launcher, preserves strict recorded identity through benchmark evidence and
  comparison, and displays supplied-live provenance in combined reports and the local portal.
  Historical omission and all fixture outcomes remain unchanged; recorded policy grants no access.
  Plan approval/corrections: [6708070839](https://github.com/CBIIT/nci-sip-mcp/issues/453#issuecomment-6708070839),
  fixture compatibility: [6708189332](https://github.com/CBIIT/nci-sip-mcp/issues/453#issuecomment-6708189332).
- #447: require the reviewed named environment for managed live execution and preserve its
  immutable, credential-free provenance through native/evidence reports. Its temporary live
  benchmark refusal was superseded by #453.
  Block caDSR
  citation transport pending #448; preserve fixture comparison and all fixture expectations.
  Plan approval: [6678764601](https://github.com/CBIIT/nci-sip-mcp/issues/447#issuecomment-6678764601),
  scope revision: [6679884146](https://github.com/CBIIT/nci-sip-mcp/issues/447#issuecomment-6679884146).
- Phase 5 #41 (A11.1–A11.2): allow the stdio client helper's caller to select its read
  timeout, retaining 60 seconds for acceptance tests. The benchmark uses 300 seconds so
  upstream retries can finish and provide their actual audit counts. A real-session
  self-test verifies the override; no assertion, request form or fixture outcome changes.
  Correct the fixture README's claim of live verification for credentialed content: the
  current live-capable tests cover protocol behavior only.
- Phase 15 #265 (§5 report outcomes): a gate that cannot run makes every tool that would pass
  INCOMPLETE: the rendered report shows "INCOMPLETE (gates not run)", the README status table
  lists those tools under INCOMPLETE.
  A skip is classified by the property its site sets (`acceptance_skip`), not by its reason
  text. The weekly live workflow's fixture run runs the permission gates as CI's does. No test
  assertion of the suite or fixture outcome changes.
- Phase 15 #221 (§5 fixture set): the 1,583 fixtures `craft.py` makes are no longer committed;
  `fixture_server.load_fixtures` builds them in memory when the manifest declares them
  (`crafted:`, the digest of what `craft.py` makes now). `pdm run acceptance-craft` writes that
  digest instead of files (`--check` verifies it, `--out DIR` writes the fixtures to read), and
  a crafted name that also lies on disk is refused. The recorded fixtures and every test's
  answers are unchanged.
- Phase 15 review (§5 outcomes, `spec/acceptance.md`): INCOMPLETE also covers a gate that could
  not run (skipped or not implemented); a gate a live run skips by design (fixture mode only)
  leaves its tools as they are. Agreed by the reviewer on #265.
- Phase 33f #359 (resolve_registry_release-1, X-21, X-17): harness-only optional/required
  registry selection; optional ordinarily skips five retained discovery/published-pin/cursor
  checks, required keeps their assertions. Both modes are self-tested in existing CI. Sponsor
  proposals remain documentation only; no server behavior or historical live report changes.
  Approval: https://github.com/CBIIT/nci-sip-mcp/issues/359#issuecomment-6399041641.
- Phase 33j #366 (X-1, X-6–X-7, X-9, X-13–X-15, X-17–X-18, X-20–X-21,
  P-6, P-9 and the marked EVS, caDSR, cross-domain and workflow requirements): mark
  229 anonymous cases live-capable, per parameter where contracts differ. All 229 passed
  in first hosted run 40255800463. Its two no-index failures were misclassified because
  local verification omitted preparation while the hosted live job prepares an index;
  reclassify them as d and retain their fixture assertions. Green hosted confirmation
  run 40257975716 observed 276 passed, 0 failed, 710 not_live and 5 skipped.
  Remove the redundant prepared prerequisite from
  six invalid-retired-value index-mode cases after each passed without preparation.
  All 991 fixture outcomes and all suite assertions remain unchanged. Extend the existing
  two-worker report check to cover marked/scenario siblings; retain failure and drift owners.
  Stored scheduled-main evidence is refreshed only from the first scheduled main run after
  merge. Approvals: https://github.com/CBIIT/nci-sip-mcp/issues/366#issuecomment-6405785833
  and https://github.com/CBIIT/nci-sip-mcp/issues/366#issuecomment-6406450495.
- Phase 33j round-one review follow-up (#366): move the live marker from the unsupported
  terminology test to its `as-prepared` parameter only. Its two index-less variants stay
  fixture-only, preserving all assertions and leaving 227 net additional live-capable cases
  from the first hosted run's 229. The follow-up hosted selection expects 274 passed,
  0 failed, 712 not_live and 5 skipped (991 total); a new milestone Acceptance (live)
  dispatch is required to confirm it. Run 40263866032 subsequently confirmed these exact
  outcomes with all 991 cases finished. Preserve earlier runs, the separate caDSR outage
  failure 40261513919, and all historical JSON.
  Clarify that live mode reuses the shared server despite `unprepared`, rather than claiming
  that every test bearing that marker is necessarily unsuitable for live selection.
  Review reference: https://github.com/CBIIT/nci-sip-mcp/issues/366#issuecomment-6406638151.

<!-- The shape of a release, from the furnished tag on:

## v1.0.0: <date>

Digest: <64 hex characters, as in approved.yaml>

- <the change> (serves <requirement id>; approval: <reference>)
-->
