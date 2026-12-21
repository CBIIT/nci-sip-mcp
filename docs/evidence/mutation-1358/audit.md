# #1358 batch 1: audit replay

1. **Inputs:** [#1342 unit export](https://github.com/CBIIT/nci-sip-mcp/actions/runs/50665658645/artifacts/17383006267) and [#1346 unit export](https://github.com/CBIIT/nci-sip-mcp/actions/runs/50670341892/artifacts/17383989632) → recurring keys in `src/nci_sip_mcp/audit.py`.
2. **Replay:** Mutmut 3.10.0 substitutions → existing tests on `e9a2d293a4503a73098eaf22dfc6596828596ec0` → first failing owner or surviving substitution.
3. **Disposition:** 55 killed by existing tests, 2 equivalent. No confirmed test gap, production or test change, allowlist addition, or change to either original `INCOMPLETE` outcome.

At step 1, Git reported the same `audit.py` blob at both run heads and the replay base: `ea661493e58503c178978c968c91234107cda61f`.
At step 2, generated names, function hashes, source spans and removed spans matched both archived `.meta` files for all 57 keys.
Each replay installed one stock substitution in a scratch archive, checked `audit.__file__`, and ran pytest with reruns disabled. The clean archive passed `tests/test_audit.py` (46 tests), then the HTTP diagnostic owner (one test). Exit 1 and a failing test node recorded a kill; no collection or infrastructure errors counted as kills.

At step 3, T01–T09 name the first existing test that failed on replay. T08 failed on the emitted message: key 21 made it invalid JSON, and key 26 made it JSON `null` instead of an object with `elapsedMs`.
The two `compact` equivalents replace `False` with `None` for flags tested by truth value. `ensure_ascii=None` still preserves Unicode; `allow_nan=None` still rejects non-standard float tokens. Both passed the same audit tests as clean source, and direct CPython 3.14 encoder probes returned the same Unicode JSON and the same nonfinite `ValueError` for both flag values.

| ID | Existing pytest node |
| --- | --- |
| T01 | `tests/test_audit.py::AuditRecordTest::test_latency_is_reported_in_milliseconds` |
| T02 | `tests/test_audit.py::AuditRecordTest::test_nonfinite_numbers_are_strings_in_nested_audit_values` |
| T03 | `tests/test_audit.py::AuditRecordTest::test_completion_counts_the_adapter_text_bytes_instead_of_reserializing_it` |
| T04 | `tests/test_audit.py::AuditRecordTest::test_completion_deduplicates_embedded_withheld_keys_without_scanning_raw_payloads` |
| T05 | `tests/test_audit.py::AuditRecordTest::test_secrets_are_removed_at_the_boundary_including_nested_metadata` |
| T06 | `tests/test_audit.py::AuditRecordTest::test_audit_json_keeps_finite_sequences_but_refuses_nonstandard_number_tokens` |
| T07 | `tests/test_audit.py::AuditAdapterTest::test_mcp_emits_one_record_with_the_result_size_release_and_caller_identifier` |
| T08 | `tests/test_http_client.py::RequestLogTest::test_diagnostics_measure_the_completed_attempt_duration` |
| T09 | `tests/test_audit.py::AuditRecordTest::test_diagnostic_verbosity_does_not_disable_audit_records` |

| Exact key suffix (prefix `nci_sip_mcp.audit.`) | Disposition |
| --- | --- |
| `x__finite_numbers__mutmut_2` | Existing T01 |
| `x__finite_numbers__mutmut_4` | Existing T02 |
| `x__finite_numbers__mutmut_5` | Existing T03 |
| `x__finite_numbers__mutmut_6` | Existing T04 |
| `x__redact__mutmut_1` | Existing T05 |
| `x__redact__mutmut_12` | Existing T03 |
| `x__redact__mutmut_16` | Existing T04 |
| `x__redact__mutmut_17` | Existing T04 |
| `x__redact__mutmut_18` | Existing T04 |
| `x__redact__mutmut_19` | Existing T04 |
| `x__redact__mutmut_2` | Existing T05 |
| `x__redact__mutmut_3` | Existing T05 |
| `x__redact__mutmut_4` | Existing T05 |
| `x__redact__mutmut_5` | Existing T05 |
| `x__redact__mutmut_6` | Existing T05 |
| `x__redact__mutmut_7` | Existing T05 |
| `x__redact__mutmut_8` | Existing T03 |
| `x_compact__mutmut_1` | Existing T06 |
| `x_compact__mutmut_10` | Existing T06 |
| `x_compact__mutmut_11` | Existing T06 |
| `x_compact__mutmut_12` | Existing T06 |
| `x_compact__mutmut_13` | Existing T06 |
| `x_compact__mutmut_14` | Existing T03 |
| `x_compact__mutmut_15` | Existing T07 |
| `x_compact__mutmut_16` | Existing T06 |
| `x_compact__mutmut_2` | Equivalent: `ensure_ascii=None` remains falsey. |
| `x_compact__mutmut_3` | Existing T06 |
| `x_compact__mutmut_4` | Existing T07 |
| `x_compact__mutmut_5` | Equivalent: `allow_nan=None` remains falsey. |
| `x_compact__mutmut_7` | Existing T06 |
| `x_compact__mutmut_8` | Existing T06 |
| `x_compact__mutmut_9` | Existing T07 |
| `x_emit__mutmut_1` | Existing T05 |
| `x_emit__mutmut_10` | Existing T05 |
| `x_emit__mutmut_11` | Existing T05 |
| `x_emit__mutmut_12` | Existing T05 |
| `x_emit__mutmut_13` | Existing T03 |
| `x_emit__mutmut_14` | Existing T03 |
| `x_emit__mutmut_18` | Existing T05 |
| `x_emit__mutmut_2` | Existing T03 |
| `x_emit__mutmut_21` | Existing T08 |
| `x_emit__mutmut_22` | Existing T03 |
| `x_emit__mutmut_25` | Existing T03 |
| `x_emit__mutmut_26` | Existing T08 |
| `x_emit__mutmut_27` | Existing T03 |
| `x_emit__mutmut_28` | Existing T03 |
| `x_emit__mutmut_3` | Existing T07 |
| `x_emit__mutmut_4` | Existing T07 |
| `x_emit__mutmut_5` | Existing T09 |
| `x_emit__mutmut_6` | Existing T09 |
| `x_emit__mutmut_7` | Existing T09 |
| `x_emit__mutmut_8` | Existing T03 |
| `x_emit__mutmut_9` | Existing T03 |
| `x_timestamp__mutmut_5` | Existing T07 |
| `x_timestamp__mutmut_6` | Existing T07 |
| `x_timestamp__mutmut_7` | Existing T07 |
| `x_timestamp__mutmut_8` | Existing T07 |
