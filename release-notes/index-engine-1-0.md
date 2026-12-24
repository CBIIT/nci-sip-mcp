# Serve the NCIt index with the terminology index engine 1.0

## Changes for users

Semantic and hybrid search now use the 1.0 storage format of the installed terminology index package. Tool names, inputs, limits and result schemas are unchanged, and so are the weights of a hybrid score: 0.55 for words and 0.45 for the vector.

What callers can notice:

- Until an operator builds a new index, semantic and hybrid search answer as they do without an index.
- Words are split differently, for example at accents, so scores and the order of close results can change.
- With a retirement filter, the word part of a score is scaled over the concepts that pass the filter, as the vector part already was.

What operators can notice:

- `evaluate`, `index-build` and `index-rebuild` return the evaluation report of the new engine. Its modes are called `lexical`, `vector` and `hybrid`, and missing concepts are listed under `missing`.
- `evaluate` on a sample measures without floors and reports `gate_applies: false`.
- `index-builds` adds `admitted`: whether a production build may be activated with this server's weights. It no longer returns `index_path`, `needs_rebuild`, `evaluation_version`, `evaluation_score` and `unclassified_source_build`; the version and score are in `evaluation_report`.
- The evaluation of a production build is now also bound to the exact revision of the embedding model. A build made with another revision of SapBERT cannot be activated.
- Once a production build was activated, a sample can no longer replace it, also not as a rollback. Keep samples in their own data directory.
- The log no longer has the events `index_model_revision_mismatch`, `index_migration_started` and `index_migration_finished`. A server with another model revision still refuses, with an `IndexModelRevisionError` record.

## Upgrade

The new version needs a new index. It uses the file `terminology_index.sqlite3` and neither reads nor changes an existing `nci_si.sqlite3`. You can build the new index with `index-build` and `index-activate` while the old server still runs, and then change the server, so that search by meaning is missing only during the restart. Without a new index, a container that requires one does not start.

Check the release first: the shipped evaluation admits only NCIt 26.11e. If EVS serves another release, the new version cannot activate a full index until an evaluation set for it exists; stay on the old version until then.

Allow disk space for both files. To go back, start the earlier server version on the same data directory. The [operator steps](https://github.com/CBIIT/nci-sip-mcp/blob/main/docs/ncit-semantic-index.md#move-from-an-earlier-version) have the order, disk space and times.

## Security

No security fixes in this release.
