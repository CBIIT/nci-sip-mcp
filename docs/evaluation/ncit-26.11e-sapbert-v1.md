# NCIt 26.11e: full-corpus engineering calibration

```text
A Recorded EVS release + pinned SapBERT + unchanged gold queries
→ B Inactive full candidate + per-query measurements
→ C One-miss / 0.05-MRR margins + release-bound shipped set
→ D Explicit evaluation gate → activation → separate composition tests
```

At A, [owner option A](https://github.com/CBIIT/nci-sip-mcp/issues/294#issuecomment-7469941139)
authorized recalibration for monthly NCIt 26.11e. The twelve engineering queries, expected
codes and categories are unchanged from the retained
`src/nci_sip_mcp/data/ncit-26.09d-sapbert-v1.json` set.
This is not SME validation or clinical suitability evidence.

At B, the [machine-readable receipt](ncit-26.11e-sapbert-v1.json) records the 7 December
2026 measurement: candidate `e383aa0419d94bbfbd72a133204db315`, 213,992 concepts and
931,725 deduplicated name/synonym/definition fields (4.354018 per concept, range 1–89).
It used SapBERT commit `090663c3ae57bf35ffe4d0d468a2a88d03051a4d`, 768 dimensions,
on an Apple M2 Pro with 16 GiB RAM. The candidate was **inactive when measured**.

At B, the full build pipeline, including release/provider startup, took 2,062.41 s
(34.37 min). Including the subsequent
measurement took 38.53 min. The database occupied 4,248,240,128 bytes; vectors occupied
2,862,259,200 bytes. Observed scratch occupancy at the recorded checkpoints peaked at
4,818,398,233 bytes. The reader retained 215 successful HTTP-200 responses, 274,485,727
body bytes. No time, disk, progress or old-floor stop rule fired. The [posted projection](https://github.com/CBIIT/nci-sip-mcp/issues/294#issuecomment-7470360283)
was an inference of 40.68 minutes and 7.46 GiB, not the measured result.

| Mode | Measured Hit@1 | Measured Hit@5 | Measured MRR@10 | 26.09d Hit@5 floor | 26.09d MRR floor |
|---|---:|---:|---:|---:|---:|
| BM25 | 11/12 | 12/12 | 0.937500 | not gated | not gated |
| Semantic (`vector`) | 10/12 | 11/12 | 0.885417 | 10/12 | 0.8354166666666666 |
| Hybrid | 11/12 | 12/12 | 0.958333 | 11/12 | 0.9083333333333333 |

At B, both gated modes meet the old floors. All three modes' aggregate metrics and
first-expected ranks equal the [historical full-corpus receipt](ncit-v1-full-corpus.json).
That does not mean every top-ten distractor is unchanged; the new receipt retains the actual
rankings. Semantic ranks `kinase inhibition`'s first expected code at 8 and `tumor` at 2;
hybrid ranks `tumor` at 2. All other first-expected ranks are 1.

At C, the [agreed margins](../retrieval-evaluation.md#calibration-and-ci) are applied
independently to each measured gated mode: one Hit@5 miss for these twelve queries and
0.05 MRR. The numerical floors therefore remain semantic 10/12 and 0.8354166666666666,
hybrid 11/12 and 0.9083333333333333. The new shipped version is
`ncit-26.11e-sapbert-v1`, bound to 26.11e/SapBERT/768; neither the judgments nor the old
files are rewritten. No dependency, scoring or indexing policy changed in the calibration PR.

At D, this receipt is an ungated measurement, not an activation bypass. A completed
candidate still needs the matching set's persisted passing evaluation before activation.
The [operator guide](../ncit-semantic-index.md#build-evaluate-and-activate) gives those
commands. Old evaluated snapshots retain their rollback behavior.

At A–D, raw bodies, request records, projection components, run output and the complete
measurement remain under `tmp/issue-294/evaluation-20261207/`. The published receipt omits
the private absolute index path, as the historical receipt does; metric values and per-query
rankings are preserved. Its source commit/hashes, model revision and runtime versions identify
the run. Subsequent semantic-subset composition tests are separate evidence on
[#294](https://github.com/CBIIT/nci-sip-mcp/issues/294), not this calibration's relevance claims.
