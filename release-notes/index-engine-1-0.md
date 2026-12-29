# Serve the NCIt index with the terminology index engine 1.0

## Changes for users

Semantic and hybrid search now use the 1.0 storage format of the installed terminology index package. Tool names, inputs, limits and result schemas are unchanged, and so are the weights of a hybrid score: 0.55 for words and 0.45 for the vector.

What callers can notice:

- Until an operator builds a new index, semantic and hybrid search answer as they do without an index.
- Words are split differently, for example at accents, so scores and the order of close results can change.
- Invisible characters inside a word, such as a soft hyphen, no longer split it, so the word is found.
- A semantic, hybrid or word search in the index refuses a query with a NUL character as `invalid_request`. A semantic or hybrid search also refuses a query that has only invisible characters.
- With a retirement filter, the word part of a score is scaled over the concepts that pass the filter, as the vector part already was.

What operators can notice:

- `evaluate`, `index-build` and `index-rebuild` return the evaluation report of the new engine. Many fields have new names; the table at the end of this section lists them. A script that reads the old names finds nothing.
- `index-build`, `index-rebuild` and `evaluate` fail with an error and exit code 1 when a production build does not pass its evaluation. Before, they returned the report with `passed: false` and exit code 0, so a script did not notice. The report is in `index-builds`, under `evaluation_report`. There is no report when the evaluation set does not fit the build (another release, model or revision), because nothing was measured.
- `index-activate` also returns `deletedBuilds`: the finished builds this activation deleted, including those left over from an earlier activation. Builds that are still to be deleted are only in `pendingRemoval`. The field is best effort: another operator command at the same time can change it, and it is left out, with the warning `index_deleted_builds_unknown` in the log, when the store cannot be read again after the activation. When the active build changes, it keeps only the activated build and the one that was active before. Activating the already active build retries pending removals without superseding another candidate.
- With `NCI_SIP_HTTP_REQUIRE_INDEX=1`, `/ready` answers 503 and the container does not start when the index cannot serve semantic and hybrid search, for example because NumPy is missing. The log names the error `IndexSearchModesError`.
- The `index` extra needs NumPy 2.5.2 or later. NumPy 2.5.0 and 2.5.1 can compute wrong similarities on Linux with an ARM processor without an error, so semantic and hybrid search can return wrong results. The locked version, 2.5.5, is unchanged.
- `evaluate` on a sample measures without floors and reports `gate_applies: false`.
- `index-builds` adds `admitted`: whether a production build may be activated with this server's weights. It no longer returns `index_path`, `needs_rebuild`, `evaluation_version`, `evaluation_score` and `unclassified_source_build`; the version and score are in `evaluation_report`.
- The evaluation of a production build is now also bound to the exact revision of the embedding model. A build made with another revision of SapBERT cannot be activated.
- Once a production build was activated, a sample can no longer replace it, also not as a rollback. Keep samples in their own data directory.
- `index-sample` is refused before any request to EVS if the data directory already holds a production build being written or already complete, even if it is not active. A production build still downloading is not in the store yet. Before, the sample became active at once and the candidate was deleted. The refusal names the build, says if it is still running and not listed by `index-builds`, and directs the operator to a separate data directory.
- The log no longer has the events `index_model_revision_mismatch`, `index_migration_started` and `index_migration_finished`. A server with another model revision still refuses, with an `IndexModelRevisionError` record.
- New log events: the warnings `index_from_earlier_version` (at start, when only the index of an earlier version is there), `index_build_unfinished`, `index_deleted_builds_unknown`, `index_evaluation_regressed` and `index_store_at_risk` (at the start of a build, when the installed SQLite has a bug that can damage the file while two connections write; use SQLite 3.51.3 or later), and the notes `index_texts_shortened`, `index_kinds_without_texts` and `index_build_not_compacted`.

What developers can notice:

- An embedding provider of your own must be a subclass of `EmbeddingProvider`. A class that only has the same methods worked before and now fails.
- `open_read_index`, `stored_concept` and `evaluate_retrieval` are gone, and `indexing.open_index` takes a context, not a directory.

The fields of the evaluation report:

| Before | Now |
| --- | --- |
| `evaluation_version`, `test_only` | `set.version`, `set.test_only` |
| `evaluation_score` | `score` |
| `thresholds.*.hit_at_5`, `thresholds.*.mrr_at_10` | `floors.*.hit_at_5`, `floors.*.mrr_at_10` |
| `release` | `releases.ncit` |
| `embedding_provider`, `embedding_model`, `embedding_dimensions` | `model.provider`, `model.model`, `model.dimensions` |
| `gold_codes_not_indexed`: a list of codes | `missing.count`, and `missing.records` with `key` and `source` |
| `results`: a list whose entries name their `mode` | `results`: an object with one entry for each mode |
| mode `bm25` | mode `lexical` |
| `mean_reciprocal_rank` | `mrr_at_10` |
| `per_query` | `queries` |
| `expected_codes`, `ranked_codes`: lists of codes | `expected`, `ranked`: lists with `key` and `source` |
| `concept_count`, `limit` | gone; `index-builds` returns `concept_count` |

## Upgrade

The new version needs a new index. It uses the file `terminology_index.sqlite3` and neither reads nor changes an existing `nci_si.sqlite3`. You can build the new index with `index-build` and `index-activate` while the old server still runs, and then change the server, so that search by meaning is missing only during the restart. Without a new index, a container that requires one does not start. Any other server starts and reports ready, and logs the warning `index_from_earlier_version`.

Do not run `index-sample` in the data directory of a full index: the new index does not know the old one, so the sample would be active at once and answer for the whole terminology.

Check the release first: the shipped evaluation admits only NCIt 26.11e. If EVS serves another release, the new version cannot activate a full index until an evaluation set for it exists; stay on the old version until then.

Allow disk space for both files. To go back, start the earlier server version on the same data directory. The [operator steps](https://github.com/CBIIT/nci-sip-mcp/blob/main/docs/ncit-semantic-index.md#move-from-an-earlier-version) have the order, disk space and times.

## Security

No security fixes in this release.
