# CDE AI Engine: published contract and access

**Contract discovered in the collaborator's 2 December 2026 package; rechecked 6 December 2026.**
The 25 October “WAIT, no contract found” finding is superseded. The Engine is a distinct
published API, not a new name for Match 2.0. This record does not adopt it.

```text
1 Portal and published Engine contract → 2 Engine operations and access evidence
3 Published Match 2.0 contract         → 4 Existing MCP matching adapter (unchanged)
2 + 4 → 5 Paired compatibility/quality evaluation (not run) → 6 Adoption/spec decision
```

## 1. Published Engine contract

At Stage 1, the portal entry is “CDE Semantic Match”; its downloadable Swagger document
identifies `info.title: CDE AI Engine`, `info.version: 1.0` and
`basePath: /rad/cdeai.api.producer.v2:cdeai_rad`. The collaborator package includes a
staging contract captured 27 November; the project's production contract was read on
3 December and again on 6 December. Both production reads returned the same body SHA-256,
`dd60a9e9762c06a275787368860a546ce5df818712297d7804d0942f11ba4c38`
([recorded contract](../../acceptance/fixtures/recorded/cadsr-contracts/cde-ai-engine.json)).
This is the original HTTP-body hash, not the hash of its fixture envelope.

At Stage 1, the contract declares HTTPS, JSON and Basic Auth; it names production host
`cadsrapi.cancer.gov`. The staging URL is separately established by the retained staging
request, not inferred from that production host.

## 2. Engine operations and recorded access

| Stage 2 operation | Published request and result |
|---|---|
| `GET /getEmbeddingVariants` | Returns `embedding_variants` with separate `cde`/`pv` catalogues. Variant records declare labels, model base/family, source field, dimensions, fine-tuning, speed tier and description. |
| `POST /performCDEAIMatch` | One `matchRequest` object; required `match_limit`, `cde_model_variant` array and `source_entities` array. Each entity requires `sequence_id` and `entity_text`; optional PVs require `pv` and may supply `vm`. |

At Stage 2, optional controls are `pv_vm_model_variant`, `cde_match_threshold`,
`pv_match_threshold`, `context_names`, `workflow_statuses`, `registration_statuses`,
`sort_metric` and `compute_auc` (`definitions.matchRequest` in the recorded contract).
The two thresholds are described as numbers between 0 and 1, with default 0.5; that prose
is not a JSON Schema minimum/maximum or a verified runtime bound. `sort_metric` describes
`cde_sim|recall_like|precision_like|f1_pv|auc_roc|auc_pr`, but supplies no schema enum.
Threshold inclusivity, metric definitions, model/index revisions, continuation, maximum
batch/result sizes, quotas, refresh cadence and registry-release pinning remain unspecified
in the reviewed contract.

At Stage 2, the matching response declares per-entity variant results and ranked candidates
with CDE ID/version/name/context/score, optional matched field/text and PV analysis.
Its top-level `apiResponse` is required, while `matchResponse` is optional
(`definitions.performCDEAIMatch_POST_response`). The contract lists 200 and 401 responses;
it does not fully establish no-match, partial-failure or masked-error semantics.

| Stage 2 contact | Recorded outcome; scope |
|---|---|
| Production contract, anonymous GET, 6 December | HTTP 200; reading a contract does not prove operation access. |
| Production `getEmbeddingVariants`, anonymous GET, 6 December | HTTP 401; no credential was sent. |
| Staging `getEmbeddingVariants`, anonymous GET, 3 December | HTTP 401. |
| Staging `getEmbeddingVariants`, credentialed assessment, 3 December `23:42:33.187576+00:00` | HTTP 401, empty body; correlation `be3dba2bae2f4b0f9490ab466f5f2a5e`. The recorded request identifies `credential_sent: true` and the staging origin; [the issued-credential record](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7418750132) identifies the file used by that assessment. |
| Production `getEmbeddingVariants`, GET with the newly issued credential, 29 December `01:21:56` UTC | HTTP 200; one `cde` variant, `CDEMeta-SapBERT`, and one `pv` variant, `PV-sapBERT`, each with 768 dimensions. |
| Production `performCDEAIMatch`, three POST requests with that credential, 29 December UTC | HTTP 200 without a match: `matchResponse: null`, `apiResponse.type: E`, "Invalid request payload", "compute_auc: Input should be a valid boolean". The requests left out `compute_auc`, which the contract does not require. |

At Stage 2, the [access evidence](../evidence/cadsr-ai-engine/access.json) preserves
the requests and refusals of 3 and 6 December without a credential value. The reason for the
staging refusal is unknown. The production answers of 29 December show access to the operations
with the newly issued credential, not a working match, and say nothing about staging.
The collaborator reports successful Engine requests and threshold effects in its supplied
analysis ([intake](https://github.com/CBIIT/nci-sip-mcp/issues/682#issuecomment-7361318047));
that is separate from this project's own requests and is not a paired quality
evaluation of the current adapter.

## 3–4. Existing Match 2.0 and MCP adapter

At Stage 3, the [recorded Match 2.0 contract](../../acceptance/fixtures/recorded/cadsr-contracts/cde-match.json)
declares `POST /cdeMatch` under `/rad/NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad`, one `apiinput`
object with `entity` and optional `entityUserTip`/`pvvmData`, and header-based filters.
It does not declare the Engine's model or threshold fields.

At Stage 4, the [existing adapter](../../src/nci_sip_mcp/cadsr_matching.py) continues to use
Match 2.0, preserving its result order and score/rule/text contract. Caller parameters
`modelVariant` and `similarityThreshold` remain `invalid_request` because **that API**
does not take them. Engine control names and response shapes cannot be substituted into
the adapter by changing its base URL. No tool, output record, local bound or fixture outcome
changes in this evaluation.

## 5–6. Connection and adoption decision

At Stage 5, a later comparison must exercise the Engine and Match 2.0 with authorized access,
recording request/contract/model/registry identities, ordered candidates, scores, failures,
counts and timings for the same caller scenarios. Access refusal must remain visible rather
than trigger an alternate-origin request. The project's fixed fixture recipes are not an
independent domain relevance benchmark; retrieval success does not establish semantic
equivalence, accuracy or superiority.

At Stage 6, adoption needs a separate owner decision and implementation issue. Any tool-contract
change remains a `spec/` decision. This record resolves the contract-discovery question;
authorized-operation compatibility, paired retrieval quality, latency and data-handling policy
remain unestablished. No private-vector-database access or local caDSR copy is proposed.

Historical sources: [8 October team response](team-responses-2026-10-08.md),
[portal](https://cadsrapi.cancer.gov/NCIAPIPortal/menu.dsp),
[published Engine JSON](https://cadsrapi.cancer.gov/invoke/pub.swagger:getSwaggerJsonDoc?radName=cdeai.api.producer.v2:cdeai_rad).
