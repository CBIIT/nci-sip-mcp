# Module contracts outside Mutmut's function catalogue

Mutmut 3 does not generate mutants for module-level statements or record declarations.
These are the independent checks for the validation and result contracts retained at cutover.

## Validation definitions

| Definition | Exact-value check |
| --- | --- |
| `MAX_QUERY_TEXT`, `MAX_SEARCH_FILTER_TEXT`, `MAX_QUESTION_TEXT`, `MAX_MATCH_TEXT`, `MAX_DICTIONARY_TEXT`, `TEXT_LIMITS` | [`test_every_specified_scalar_has_its_concrete_public_schema_maximum`](../tests/test_input_boundaries.py) checks every published path and maximum. |
| `MAX_SAMPLES_PER_COLUMN`, `MAX_PERMISSIBLE_VALUES_PER_ENTITY`, `LIST_LIMITS` | [`test_published_nested_list_schemas_allow_ten_and_empty_but_not_eleven`](../tests/test_input_bounds.py) checks the schema and the boundary. |
| `MAX_TEXT_TARGET_BYTES` | [`test_optional_text_branch_without_original_guidance_starts_with_the_limit`](../tests/test_input_boundaries.py) checks the 7,000-byte limit in the published guidance; the encoded-target tests exercise refusal. |
| `MAX_DESCENDANT_CLOSURE_CONCEPTS` | [`test_boundary_closure_still_returns_records_and_checks_only_once`](../tests/test_closure_bounds.py) accepts 1,000; the overflow check names that exact limit. |
| `MAX_SEARCH_LIMIT`, `MAX_INDEX_SEARCH_LIMIT` | [`test_search_arguments_are_normalized` and `test_search_rejects_blank_query_bad_limit_and_unknown_mode`](../tests/test_validation.py) cover 100/101; [`test_evaluation_accepts_index_limit_not_cli_limit`](../tests/test_index_boundary_records.py) covers 1,000/1,001. |
| `TERMINOLOGY_FORM`, `RELEASE_FORM`, `NCIT_CODE_FORM`, `NCIT_SUBSET_FORM`, `REGISTRY_ID_FORM`, `ITEM_VERSION_FORM` | [`test_every_pattern_of_the_specification_is_the_form_of_that_identifier`](../tests/test_identifier_forms.py) compares exact forms. [`test_code_must_be_c_followed_by_digits_only`](../tests/test_validation.py) exercises `NCIT_CODE_RE`. |
| `Profile` / `PROFILES`, `UpstreamMode` / `UPSTREAM_MODES`, `ReleaseChannel` / `RELEASE_CHANNELS` | [`test_quickstart_documents_the_closed_value_sets_of_the_code`](../tests/test_docs.py) compares the documented sets and the runtime sets. |
| `Transport` / `TRANSPORTS`, `HTTPSessions` / `HTTP_SESSIONS`, `HTTPAuthMode` / `HTTP_AUTH_MODES` | [`test_startup_lists_the_exact_supported_transport_and_http_modes`](../tests/test_config.py) compares the full allowed values in each configuration error. |
| `SearchMode` / `SEARCH_MODES`, `Direction` / `TRAVERSAL_DIRECTIONS`, `EdgeType` / `TRAVERSAL_EDGE_TYPES` | [`test_operator_refusals_list_the_exact_search_modes_and_traversal_choices`](../tests/test_validation.py). |
| `ConceptInclude`, `IndexedSearchMode`, `PublicSearchMode`, `RetiredSelection`, `HierarchyDirection`, `NeighborhoodKind`, `DataElementInclude`, `RegistrySearchMode`, `MatchStrictness`, `CodeMapSource`, `CrossDomainTerminology` | [`test_input_schemas_state_what_the_specification_says_of_each_argument`](../tests/test_server.py) checks the exact public sets. The indexed modes are the common subset of both published search modes. |
| `ErrorDetailKey`, `ReleaseSelection` | [`tests/test_error_details.py`](../tests/test_error_details.py) checks the spec key union; [`test_completion_audit_names_all_three_selection_sources`](../tests/test_release_selection.py) checks the emitted selection values. |
| `ProvenanceSource`, `ServedBy`, `Polarity`, `TruncationBound`, `DatasetName`, `UnresolvedConceptReason`, `RelationshipKind` | [`test_result_record_closed_values_match_specification` and `test_catalogue_closed_values_match_specification`](../tests/test_registry.py). |
| `GraphConceptRole`, `StoredValueConfidence`, `GRAPH_CONCEPT_ROLES`, `INDEXED_SEARCH_MODES` | [`test_graph_roles_and_stored_value_confidence_have_exact_published_values`](../tests/test_registry.py) checks the published enums; [`test_index_search_returns_scored_indexed_concepts_and_the_named_one_first_page`](../acceptance/tests/test_evs.py) exercises both indexed modes through `search_concepts`. |
| `DataElementConceptRole`, `MatchedItemType` | The enum checks in [`CaDSRRecordSchemaTest`](../tests/test_cadsr_protocol.py) compare the actual published values. |

## Server result records

* [`test_content_item_keys_and_optionality_match_specification`](../tests/test_registry.py)
  compares the records in `ITEM_TYPES` and the additional items owned by that test against
  `spec/records.yaml`.
* [`test_all_cadsr_record_keys_and_optionality_match_specification` and
  `test_nested_record_fields_match_the_specification_declarations`](../tests/test_cadsr_protocol.py)
  cover the caDSR records in `RECORD_TYPES` and the nested records named in those tests.
* [`test_provenance_schemas_match_the_exact_fields_of_each_record` and
  `test_a_traversal_relationship_requires_its_kind_and_name`](../tests/test_provenance.py)
  pin `Provenance`, `GraphProvenance`, `TraversalProvenance` and `Relationship`. The first three
  include the inherited `_ProvenanceFields`.
* [`test_result_records_without_field_tables_publish_exact_shape`](../tests/test_registry.py)
  pins the records listed in the [field-set fixture](../tests/fixtures/result-record-fields.yaml).
  `MapsetStoredValue` and `CrosswalkStoredValue` include the inherited `_StoredValue` fields.
  `test_stored_values_and_truncation_publish_both_and_only_their_record_variants` pins both unions.

## Acceptance result definitions

[`acceptance/selftests/test_results.py`](../acceptance/selftests/test_results.py) contains the
exact common field and specification mapping checks for `CARRIED` and `PROVENANCE_FIELDS`, and the
literal unpinned-record check for `UNPINNED_REGISTRY`. The exact graph IRI and unpinned cache boundary
are checked by `test_graph_provenance_diagnostics_name_the_unverifiable_fields` (`NCIT_GRAPH`) and
`test_a_caching_hint_fits_the_class_of_what_the_content_holds` (`SHORT_TTL`). The recorded-listing
fixture checks the date of the designated export (`EXPORT_LISTING` and `EXPORT`).
