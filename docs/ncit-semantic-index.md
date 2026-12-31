# The interim NCIt semantic index

For operators building an NCIt index and reviewers assessing its retrieval evidence. This guide
explains the current field/model policy and the complete build-to-rollback task. For a small
smoke installation, use the [local guide's index sequence](local-guide.md#index); for storage
and request internals, see the [architecture](../ARCHITECTURE.md#build-a-local-index).

## Why the index exists

The [recorded EVS contract and semantic-search request](upstream/evs.md#evs-semantic) do not
supply the semantic retrieval required here. M4.1 is the explicit interim exception to A9.2's
restriction on local indexes and derived rankings ([specification](specification.md#the-local-ncit-index-the-one-interim-exception)).
The index uses content from one recorded EVS NCIt release; results identify that release and
`source: evs_index`. It neither invents terminology content nor silently replaces a live answer.

The intended long-term home is EVS. The [handover contract](index-migration.md) describes the
portable read boundary and future ownership, not an implemented hosted endpoint or delivery
date. EVS lexical search, local semantic retrieval and graph traversal answer different questions;
a semantic score does not establish a terminology relationship or a clinical conclusion.

## What is embedded

The build extracts the preferred name from EVS `name`, synonym text from each returned
`synonyms[].name`, and definition text from `definitions[].definition`. Missing or empty synonym
and definition entries supply no field. Nonblank text becomes a separate field vector:

| Field | Text policy | Match label |
|---|---|---|
| Preferred name | One returned name | `name` |
| Synonym | Each returned nonempty synonym name | `synonym` |
| Definition | Each returned nonempty definition | `definition` |

Identical text is stored once **within a concept**, with name before synonym before definition
when the same string occurs in several fields. Whitespace-only fields are excluded. Text is
otherwise preserved: deduplication is exact-string, not case folding or whitespace normalization,
and equal text in different concepts remains separate. Concept codes, relations, hierarchy and
other properties are not concatenated into an embedding. Raw EVS payloads remain available for
an explicit offline rebuild; absent content is not filled in.

[`indexing.py`](../src/nci_sip_mcp/indexing.py) selects the texts (`index_record`, `PROFILE`), and the
installed package's [engine](https://github.com/hniedner/terminology-semantic-index/blob/6559a29107f0c8518eb3e8d7aea818cfbde4bbdf/src/terminology_semantic_index/engine.py)
stores them. It processes batches of **64 concepts**, encoding all of their selected fields outside
write transactions. This is a concept-batch size, not an explicit sentence-transformers inference
batch size. It validates vector count and dimensions, and stores finite little-endian float32 vectors.
The complete query string is passed separately to the same provider/model, subject to that
model's tokenization and truncation limits.

## Model, rationale and reproducibility limits

The default deterministic `hashing` provider (`hashing-128`) supports tests and local smoke runs
without model downloads. It is not the real-model retrieval-quality baseline. The optional
`sentence-transformers` provider can load a configured model; the recorded full-corpus
calibration used **`cambridgeltl/SapBERT-from-PubMedBERT-fulltext`**, **768 dimensions**, revision
**`090663c3ae57bf35ffe4d0d468a2a88d03051a4d`**.

The [SapBERT paper](https://aclanthology.org/2021.naacl-main.334/) describes aligning biomedical
entity-name representations through synonym supervision from UMLS. The
[model card at the recorded revision](https://huggingface.co/cambridgeltl/SapBERT-from-PubMedBERT-fulltext/blob/090663c3ae57bf35ffe4d0d468a2a88d03051a4d/README.md)
identifies its PubMedBERT abstract/full-text base and English UMLS training. These provide a
technical rationale for trying it on NCIt names and synonyms. This is a present rationale;
the repository's retained calibration and decision records contain no comparative model-selection
bakeoff. They establish neither superiority over alternatives nor clinical or sponsor validation.
Definitions provide additional indexed fields, but the model card's entity-name task does not
by itself establish quality for arbitrary long definitions or downstream workflows.

The concrete [provider](../src/nci_sip_mcp/context.py) loads a
`SentenceTransformer` from the model directory or the cached Hub snapshot, found in the cache sentence-transformers
downloads to (`SENTENCE_TRANSFORMERS_HOME` when set, else the Hugging Face hub cache; a cached
snapshot is used as it is; refresh the cache to update the model, since only an empty cache downloads) and calls `encode` with `normalize_embeddings=True` and
`show_progress_bar=False`, then converts the result to float32. Pooling, tokenization, truncation
and inference batching are delegated to the loaded model/library; this wrapper specifies no
CLS pooling or model-card example length. Do not copy those example settings into a description
of the historical calibration without evidence that they were used.

Runtime compatibility checks **provider, model name and dimensions**, and the model **revision**
of every build that stores one: it is refused unless the serving revision is known and equal. A build records the commit of the model files that embedded it, read
from the same cache (a Hub model's `snapshots/<commit>` folder; no download or Hub
call is added for it). The cases:

- Stored and runtime revisions known and equal: served.
- Both known and different: search and evaluation refuse with an error that names both; `/ready`
  and container start-up refuse with an `IndexModelRevisionError` record. Serve the model files the build was embedded with, or run `index-rebuild`
  with the serving model and activate its evaluated build.
- Stored known, runtime unknown (a custom provider that cannot tell): refused the same way,
  because the two cannot be compared.
- Stored unknown (built with a custom provider that cannot tell): served after the
  checks above, and one `index_model_revision_unknown` record per build and process is logged. A
  stored build is never backfilled; rebuild to record a revision. `index-builds` shows
  `embedding_revision` (`null` when unknown). The hashing provider's revision names its algorithm.

A model supplied as a directory is identified by its content: the revision is `sha256:` followed
by the SHA-256 of the lines `<relative path>\0<file SHA-256 hex>\n` for every file. The path
is relative to the directory (which may itself be a link), uses `/` as separator on every
platform and has no leading `./`; the hex is lowercase; the lines are sorted as strings by code
point, joined without separator and encoded as UTF-8 before hashing. A file link counts as the content of its target under the link's own path (a Hub
snapshot folder of links into `blobs/` hashes like a copy); location and modification time do not
count, a changed byte, a rename or an added file does. A directory link, a broken link, a special
file or an empty directory is refused, naming the path. Copy a model directory unchanged: the
path comparison is exact, including case. The hash covers the files as read once, when the
provider is created (at build and at start-up), so the container serving `/model` refuses to start
when the directory it finds then differs from the one the index was embedded with. The directory,
including the targets of its links, must stay unchanged while a process runs: a later or
concurrent change is not detected. On one proxy sample (the cached `all-mpnet-base-v2` snapshot,
438.7 MB in 11 files, warm file cache, one machine; not the SapBERT model) hashing took about
0.17 s; this is not an upper bound, since a cold cache or network storage can be slower. Preserve the actual
software versions and evaluation data externally when reproducing a run; the commands below
alone do not provide a byte-reproducible model pin.

## How retrieval uses the fields

MCP lexical/typeahead queries retain EVS ordering and do not use this index. The CLI's local
`bm25` mode uses SQLite FTS5; semantic mode (internally `vector`) scores every indexed field
against the query vector. Hybrid combines per-query normalized components as
`0.55 * BM25 + 0.45 * vector`. The package's own default weights differ (0.3 and 0.7); this server keeps the ones its evaluation
floors were measured with. Local lexical candidate selection uses only the first 64 tokens;
this 64-token preselection does not apply to the string passed to the vector encoder. The exact scan has no approximate-neighbor candidate cap.

Each concept appears once, with its winning field in `matchedOn`. Field-score ties prefer name,
then synonym, then definition. Exact preferred-name comparison separately applies Unicode NFC,
case folding and whitespace collapsing: an exact name scores 1 and wins ties, with concept code
ordering remaining ties. That comparison does not rewrite the text sent to the embedding model.
Scores rank one query; they are not comparable across queries or calibrated probabilities.
Paging retains a single build/release identity, and replacing a build expires its indexed cursors.
See [scoring and paging internals](../ARCHITECTURE.md#search) for the complete mechanics.

The [October 5, 2026 calibration notes](evaluation/ncit-v1-notes.md) and
[original report](evaluation/ncit-v1-full-corpus.json) cover NCIt 26.09d: 213,524 concepts and
928,520 deduplicated fields. **That candidate was never activated.** The twelve engineering
queries, recorded rankings and latency experiment are historical evidence, not a report of a
currently installed index or a new benchmark. The [evaluation protocol](retrieval-evaluation.md)
owns metric definitions, exact floors and SME validation. Acceptance checks protocol behavior;
hashing CI checks the evaluation machinery; neither establishes real-model retrieval quality.

The shipped calibration now uses [the 7 December 26.11e measurement](evaluation/ncit-26.11e-sapbert-v1.md):
213,992 concepts and 931,725 fields. Its aggregate metrics and first-expected ranks match the
historical receipt, so its numerical floors are unchanged. The new candidate was inactive when
measured; that receipt is not a claim about a currently installed or deployed index.

**The floors come from the engine of the earlier server versions.** The current engine splits words
differently, for example at accents. Its authors
[repeated the measurement](https://github.com/hniedner/terminology-semantic-index/blob/6559a29107f0c8518eb3e8d7aea818cfbde4bbdf/examples/ncit/README.md#the-measured-sets)
on full NCIt 26.11e with the weights 0.55 and 0.45 on 23 December 2026 and report the same figures. That run used
the package's own example, not this server's build command, so it supports the floors but does not replace the
evaluation of your build. On 27 December 2026 this server's own `index-rebuild` of the 213,992 stored 26.11e records
passed every floor with the same figures: hybrid hit@5 1.000 and MRR@10 0.958, semantic 0.917 and 0.885. It used a
release candidate of the engine, a wheel built from its source with the SHA-256
`70c6a33267f56ca310727c655802be198b510cf769d6c9a5715ad0f2da92c74d`, not the published 1.0.0rc3. The server keeps
the questions and floors in a set of its own, `ncit-26.11e-sapbert-mcp-v1`, bound to the model revision above, the
texts and the weights.

## Search time and memory

Semantic and hybrid search compare the question with every stored vector, 2.9 GB for 26.11e. They are fast only
when the operating system can keep those vectors in memory; otherwise each search reads them from the disk again.

Measured on 27 December 2026 on one Apple M2 Pro with 16 GB, full 26.11e, SapBERT, through the MCP server over
stdio in a running process, without the time EVS needs to name its release. Each figure is the median of a whole call,
over two rounds of the same questions:

| Memory | Index | Semantic | Hybrid |
| --- | --- | --- | --- |
| Held by other programs | Engine of the earlier versions, 30 questions | 10.4 and 10.6 s | 10.1 and 10.2 s |
| Held by other programs | This version, 30 questions | 7.0 and 7.2 s | 7.2 and 7.3 s |
| Held by other programs | This version, compacted copy, the first 10 of them | 9.7 and 9.6 s | not comparable, programs were being closed |
| After some of them were closed | This version, compacted copy, the same 10 | 4.2 and 3.7 s | 4.8 and 3.9 s |

- **The first figures are those of a computer short of memory.** Other programs held it, and one search read more than
  7 GB from the disk. Compare the first two rows with each other, not with another computer.
- **With more memory, semantic search took less than half the time:** the last two rows are the same file and the same
  questions. One search then still read 2.5 to 3.1 GB, and single searches still took up to 9.5 s, so the memory was still not enough.
- **The first searches after a start are slower**, 7 to 14 s here, and loading the model takes 5 to 7 s before that.
- The compacted copy was slower than the file it was made from. The cause is not known.
- The second row was measured with the engine wheel named above, the last two with the release candidate before it. That
  one took 7.2 to 7.7 s in the conditions of the second row, with the same answers.

So leave several gigabytes of memory free for the file cache, besides the server's own, and measure on your own computer.

## Build, evaluate and activate

Use a Git checkout with its tags and complete [checkout setup](../CONTRIBUTING.md#set-up)
before installing the optional embeddings group.
For the first build, choose a writable **absolute** data directory below; replace the example
path. Developer samples need their own separate directory. Full-build candidates and the active
snapshot coexist in **one index database**, distinguished by build IDs, so atomic activation and
rollback use that same directory. Reuse it for subsequent candidates; do not create a fresh
directory for each build. Obtain model assets and authorize EVS access before this operator task. It can be expensive and requires disk space for
the database, download spool and retained builds. If the download runs out of temporary
space, free space in the system temporary directory or set `TMPDIR` to a writable directory
with enough space before rerunning `index-build`. Installing the optional embeddings group and
constructing its provider may download model assets; opening the index database itself does not.

```bash
pdm install --check --no-self --without acceptance --without workflow-lint -G embeddings
export NCI_SIP_DATA_DIR=/absolute/path/to/dedicated-ncit-index
export NCI_SIP_EMBEDDING_PROVIDER=sentence-transformers
export NCI_SIP_EMBEDDING_MODEL=cambridgeltl/SapBERT-from-PubMedBERT-fulltext
pdm run nci-sip-mcp release-info
```

Check the model's revision before a build, because another one is refused only after it. The cache must name
the recorded commit. The cache path checks `SENTENCE_TRANSFORMERS_HOME`, then `HF_HUB_CACHE`, then the
legacy `HUGGINGFACE_HUB_CACHE`, and otherwise uses the `hub` directory under `HF_HOME`. If `HF_HOME`
is unset, it uses `huggingface` under `XDG_CACHE_HOME` or, by default, under `$HOME/.cache`.

```bash
CACHE_ROOT="${SENTENCE_TRANSFORMERS_HOME:-${HF_HUB_CACHE:-${HUGGINGFACE_HUB_CACHE:-${HF_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/huggingface}/hub}}}"
MODEL_CACHE="$CACHE_ROOT/models--cambridgeltl--SapBERT-from-PubMedBERT-fulltext"
cat "$MODEL_CACHE/refs/main"
```

If the file is missing or names another commit, fetch the recorded one. A download by commit does not write that
file, and without it the model is not found offline, so write it too. `refs/main` is shared by all programs that use
this cache: afterwards they also load the recorded commit when they name no other. If the download fails,
the file stays as it was:

```bash
REVISION=090663c3ae57bf35ffe4d0d468a2a88d03051a4d
pdm run hf download cambridgeltl/SapBERT-from-PubMedBERT-fulltext --revision "$REVISION" --cache-dir "$CACHE_ROOT" &&
  mkdir -p "$MODEL_CACHE/refs" &&
  printf %s "$REVISION" > "$MODEL_CACHE/refs/main"
```

**Stop and inspect the selected release before building.** The shipped calibration matches
NCIt 26.11e and the SapBERT revision named above, with 768 dimensions. If the selected release, model or revision differs, do not start a full
build under those floors: agree a separately reviewed [full-corpus calibration](retrieval-evaluation.md#calibration-and-ci)
first. For a
smoke check only, use the separate sample path instead. `index-build` takes the release by name
and reads its stated OWL archive from the EVS file server (`NCI_SIP_EVS_FTP_URL`); it never
follows the latest alias or asks EVS REST.

With the intended release/model and applicable calibration confirmed, build and list candidates:

```bash
pdm run nci-sip-mcp index-build --release 26.11e [--sha256 HEX]
pdm run nci-sip-mcp index-builds
```

The build downloads `archive/<release>_Release/Thesaurus.OWL.zip` in one attempt and checks that the
reply is a ZIP (the server answers an unknown name with an HTML page), the optional SHA-256 (lowercase
hexadecimal), the member
`Thesaurus.owl`, its size and CRC, and that the file declares the requested release, before the first index
write. Each class with its axioms becomes one record of what the file states; a duplicate code fails the
build. `active` is false exactly when a `P310` status is `Retired_Concept`. The archive, member and digest
are recorded in the `index-build` result and every concept's provenance. It then embeds
into a `building` snapshot and marks it complete only after all batches succeed. Interrupted
partial builds never serve or activate; stale work is reaped after checking its builder lease.

A full build is an **inactive production candidate**. Here “production” is the internal build
classification, not a statement that the server is deployed in production. `index-build`
automatically evaluates it and returns `buildId`, manifest and evaluation report on success, with
`deprecatedWithoutRetiredStatus`: how many concepts the file marks deprecated that stay active. A failed
evaluation returns no report: `index-build`, `index-rebuild` and `evaluate` then return an error that names
the build, and exit with 1.
The report with every question is in `index-builds`, under `evaluation_report` of that build. If the evaluation set
does not fit the build (another release, model or revision), nothing was measured and there is no report.
Missing calibration or a failed evaluation must be resolved before activation, not bypassed. A completed candidate can remain inactive after such failure;
inspect `index-builds` and the error's next step. The existing active build continues serving.

Set `BUILD_ID` to the exact completed candidate ID returned/listed, then inspect its manifest and
report: release, provider/model/dimensions, corpus count, evaluation version, missing expected
concepts and pass/fail. Record the former active ID for rollback before changing it.

```bash
pdm run nci-sip-mcp evaluate --build-id "$BUILD_ID"
pdm run nci-sip-mcp index-activate "$BUILD_ID"
pdm run nci-sip-mcp index-builds
```

Evaluation reads that candidate without activating it. Activation requires a passing report
bound to its build/release/embedding identity and changes the active snapshot atomically.
**When the active build changes, activation retains only the selected build and the former active build.** It deletes every other
completed build, also one that passed its evaluation and was never active; `deletedBuilds` in the
result names those that are gone. It is best effort: another operator command at the same time can change it, and
it is left out, with the warning `index_deleted_builds_unknown`, when the store cannot be read again after the
activation. So look at `index-builds` first when several candidates wait. The other
completed snapshots are hidden at once (they no longer appear in `index-builds` and cannot be
activated) and deleted after the activation commits. A failed deletion never undoes the
activation: after a storage failure while deleting, the result lists the builds still awaiting
removal in `pendingRemoval`, the log carries a warning `index_build_removal_pending`, and their
disk space stays in use until a later activation, for example `index-activate` of the already active build, removes them.
The retry names removed builds in `deletedBuilds`, including builds superseded by the earlier activation. A removal
frees pages inside the SQLite file for reuse; the file itself does not shrink. Preserve
needed evidence/backups before activation; do not assume every listed candidate will remain
available. If two operators activate different candidates at the same time, one command can refuse because
its candidate was superseded and is no longer complete. List builds again before choosing a candidate.
Verify search/readiness with the same embedding settings
and intended release after activating; distribute matching assets separately to any serving replica.

A production build cannot be rolled back to a sample. For rollback, set `PREVIOUS_BUILD_ID` to the retained predecessor, keep its matching embedding
settings and model files (the revision check applies to a rollback too), and explicitly
activate it:

```bash
pdm run nci-sip-mcp index-activate "$PREVIOUS_BUILD_ID"
```

A developer `index-sample` instead activates its named subset and has no production evaluation
claim. It is refused while a production build is being written to this store or has finished, active or not.
A production build still downloading is not in the store yet. The refusal names a running build even though
`index-builds` lists only completed builds. Do not run a sample and a production build
in one directory: a build that starts and finishes while the sample is embedding is not noticed. Use its
[separate sample data path](local-guide.md#index); do not treat a successful five-concept smoke
run as a complete NCIt candidate. Plain `evaluate` reports on the active build, while
`evaluate --build-id` selects a completed candidate explicitly.

## Rebuilds and future handover

To re-embed stored raw concepts with selected settings, set `SOURCE_BUILD_ID` to a completed
snapshot and run `pdm run nci-sip-mcp index-rebuild "$SOURCE_BUILD_ID"`. This avoids an EVS download,
not model loading; make the model assets available. It creates another inactive build and
requires fresh evaluation before explicit activation if the source was a production build. For
the recorded SQLite page-layout experiment, see the
[calibration reproduction notes](evaluation/ncit-v1-notes.md#reproducing-the-evidence).

### Move from an earlier version

Earlier versions keep their index in `nci_si.sqlite3`, this one in `terminology_index.sqlite3`. It does
not convert the old file, and neither reads nor changes it. So both can lie in one data directory, and
you can build the new index while the old server still answers.

**Before you start**

- **Release:** `index-build --release` names the release, and the shipped evaluation admits only
  NCIt 26.11e. Build another release only once an evaluation set for it exists: the new version could
  build that index but not activate it.
- **Model:** the SapBERT revision named [above](#model-rationale-and-reproducibility-limits). Another revision
  is refused, but only after the build.
- **Disk:** keep room for the old file and the new one. One full build of 26.11e takes 3.9 GB; it took 4.2 GB
  in the old format. The new file grows to three builds during later builds and does not shrink, and while a
  build is removed its `-wal` file can take the size of one more. Plan about 16 GB, besides the old file and
  temporary space.
- **Time and memory:** `index-build` took 47 minutes for 26.11e on an Apple M2 Pro with 16 GB on 24 December
  2026, with the former EVS REST download and the evaluation, and used up to 2.9 GB of memory. The real
  26.11e archive build used one EVS request, took 2,016.67 seconds (about 34 minutes), and peaked at
  570,851,328 bytes of memory. It was run on code `a4ff3da6` and was not activated; the model was already
  on disk.
  On the same computer `index-rebuild` took 33 and 36 minutes on 27 December from the stored records, without a
  download; other programs were working during the longer one. Both runs used up to 2.9 GB of memory too.
  An interrupted build starts again from the beginning.

**Switch**

1. Leave the old server running. Install the new version in an environment of its own.
2. With the new version, the data directory and the model settings of the old server, run `index-build --release 26.11e`.
   It evaluates the build. For a developer sample run `index-sample`, which activates at once, and go to step 4.
   Never do that in the data directory of a full index: the new store does not know the old one, so the sample
   would answer for the whole terminology.
3. Check the report, then run `index-activate` with the new build id. The old server does not notice.
4. Check with `index-builds` that the new build is active. Stop the old server and start the new one on the same
   data directory. `/ready` must answer 200, and a semantic search must return results.

Semantic and hybrid search are missing only while the server restarts. If you start the new server
first, they answer `capability_unavailable` until a build is active, and everything else works. The log then has
the warning `index_from_earlier_version`. With
`NCI_SIP_HTTP_REQUIRE_INDEX=1`, `/ready` answers 503 until then, and the container refuses to start.

**Containers and replicas:** do steps 1 to 3 in an operator workspace. Then copy the store into a new, empty
directory for each replica; this command also works while the store is in use:

```bash
pdm run python -m sqlite3 /build/terminology_index.sqlite3 "VACUUM INTO '/replica/terminology_index.sqlite3'"
```

The copy has no write-ahead log. While something writes to it, searches in it wait. So build and activate in the
workspace and copy again, not in a copy that a server uses.

**Go back:** stop the new server and start the old version on the same data directory. It serves the old
file as before, and the new file does not disturb it. You can change forward again in the same way. Two
limits apply: the old index still holds its old release, and cursors do not survive a change of version.

**If a store cannot be used:** commands and server refuse to start with a damaged file or one of another
format. Move `terminology_index.sqlite3` with its `-wal` and `-shm` files out of the data directory, or
select another directory, and build again.

**If a build was made by another rule for words:** a build records the rule by which its texts were split into
words, and a server searches only builds of its own rule. For any other, searches fail and `/ready` answers 503.
Run `index-rebuild` with the build id from `index-builds`, which downloads nothing, and activate the new build.

**If the log warns `index_store_at_risk`:** the SQLite of this Python has a
[bug](https://sqlite.org/wal.html#the_wal_reset_bug) that can damage the file when two connections write at the
same instant. Use SQLite 3.51.3 or later, or let only one process write and serve a copy made as above.

**Clean up:** delete `nci_si.sqlite3` and its `-wal` and `-shm` files only when you no longer need the way back.

Recalibrate after model/release/field-policy or judgment changes; retain full per-query reports,
asset/software identities and approval evidence. Historical 26.09d results cannot certify a newer
release. Follow the [SME protocol](retrieval-evaluation.md#nci-sme-validation-protocol) before
calling judgments SME-validated, and the [EVS migration guide](index-migration.md) for a future
hosted replacement. That handover, adapter and switch remain unimplemented; current commands
continue to operate the local index.
