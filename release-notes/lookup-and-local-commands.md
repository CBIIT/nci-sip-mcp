# Concept lookups and local commands

## Changes for users

`get_concepts` rejects codes containing commas before contacting EVS. EVS uses commas
to separate codes in a batch.

The installer's stdio `start` command prints absolute paths for the executable and data
directory so the client can launch the server from another directory.

When `index-sample` reads several EVS batches, each concept now retains the retrieval
time of its own batch instead of the time the download finished.

## Upgrade

Use `get_concept` for a single code containing a comma.

## Security

No security fixes in this release.
