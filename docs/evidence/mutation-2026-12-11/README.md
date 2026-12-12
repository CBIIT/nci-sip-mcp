# Frozen #906 mutation debt — 11 December 2026

This snapshot records the evidence used to [make mutation advisory](https://github.com/CBIIT/nci-sip-mcp/issues/906#issuecomment-7641626836). Both runs used Mutmut 3.10.0, attempt 1, at `5ed4b05332f3e75970b19de0c922f6209b4f4391`. Findings are candidates for triage, not product defects or accepted equivalences.

| Scope | Exact base | Original verdict | Aggregate |
|---|---|---|---|
| Broad `48814957422` | `93160532dd8a5bd17f0bf89d900bbd12ddb37625` | [16565834087](https://github.com/CBIIT/nci-sip-mcp/actions/runs/48814957422/artifacts/16565834087) | 695 KILLED, 64 SURVIVED, 16 TIMEOUT |
| Narrow `48815003432` | `627076ce3567f5e5593582558c62b08a6954798f` | [16579660200](https://github.com/CBIIT/nci-sip-mcp/actions/runs/48815003432/artifacts/16579660200) | 170 KILLED, 8 SURVIVED |

The two `*-verdict.jsonl` files are byte-for-byte copies of the original verdict members. All 178 narrow keys have identical broad verdict rows, including the eight survivors. The snapshot therefore assigns 80 unique aggregate findings:

| Existing issue | Unique keys | Disposition |
|---|---:|---|
| [#931](https://github.com/CBIIT/nci-sip-mcp/issues/931) | 8 | Standalone caDSR tests and approved pragma work; no #923 integration. |
| [#927](https://github.com/CBIIT/nci-sip-mcp/issues/927) | 1 | `_owned_health` read-timeout witness only. |
| [#932](https://github.com/CBIIT/nci-sip-mcp/issues/932) | 26 | Startup settings and transport admission triage. |
| [#933](https://github.com/CBIIT/nci-sip-mcp/issues/933) | 18 | Production inherited-listener validation and launcher triage. |
| [#934](https://github.com/CBIIT/nci-sip-mcp/issues/934) | 27 | Owned-server readiness and process lifecycle triage. |

The `*-sites.jsonl` files cover these 80 keys plus 247 keys with only incomplete leg evidence. Each row has an exact frozen key, file and function, source and removed spans, original source, exact extracted unified diff and hashes, and the owning issue. The original source files are byte-identical to their copies at the cited `snapshot_source` links. The extraction generated code without executing it or invoking tests. Full generated name sets, source and removed spans, and Mutmut function hashes agreed with 65 archived metadata files. The previously available 22 diffs corroborated the changed lines. Ordinals are specific to this source, version and generator configuration; use the exact diff to reconcile another run.

`fixture-infra.jsonl` preserves 244 broad observations and 36 repeated narrow observations separately, including fixture `INFRA` for caDSR init 4/8/12. `timeouts.jsonl` preserves 27 broad leg observations across 19 keys, including three acceptance/unit timeouts with an aggregate kill in another leg. [#935](https://github.com/CBIIT/nci-sip-mcp/issues/935) owns the 247 leg-only keys. Missing receipts remain visible; an aggregate kill does not certify every leg. Neither table rewrites the raw verdicts.

`provenance.json` records run and revision identity, original artifact URLs and digests, extraction method and source hash, and expiry (baseline artifacts 12 December 2026; verdict and leg artifacts 10 January 2027). The snapshot does not need those URLs to retain the verdict rows, exact diffs or incomplete leg dispositions. `SHA256SUMS` records the contents; from this directory run `shasum -a 256 -c SHA256SUMS` to verify them. The original archives also contain transient worker logs and coverage data; this snapshot retains the verifiable verdict, scope and debt evidence required for cutover.
