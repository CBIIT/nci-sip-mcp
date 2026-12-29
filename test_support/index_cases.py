"""Index builds for tests, written through the server's own records and the package's index."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.index_adapter import open_semantic_index
from nci_sip_mcp.indexing import (
    PROFILE,
    SemanticIndex,
    SourceRelease,
    evaluation_sets,
    index_record,
)


def open_test_index(path, provider=None):
    return open_semantic_index(path, provider or HashingEmbeddingProvider())


def _inputs(rows, date):
    rows = list(rows)
    release = SourceRelease(rows[0]["terminology"], rows[0]["version"], date)
    policies = {release.source: PROFILE.policies["ncit"]}
    records = [index_record(raw, release) for raw in rows]
    return records, [release], replace(PROFILE, policies=policies)


def activate_sample(index, rows, date=None):
    """Add the concepts to the active sample, or start one, as `index-sample` does."""
    return index.upsert_records(*_inputs(rows, date))


def inactive_build(index, rows, date=None, kind="sample"):
    return index.build(*_inputs(rows, date), kind=kind)


def build_ids(index):
    return {build.manifest.build_id for build in index.list_builds() if build.state == "complete"}


def no_hits():
    """Let indexed searches run as usual and then find nothing."""
    find_page = SemanticIndex.search_page

    def empty(*args, **kwargs):
        return replace(find_page(*args, **kwargs), hits=(), total=0)

    return patch.object(SemanticIndex, "search_page", empty)


def rewrite_payload(index, key, path, value):
    """Change a stored payload behind the engine, as only damage or a foreign writer could."""
    with closing(sqlite3.connect(index.store.path)) as conn, conn:
        changed = conn.execute(
            "UPDATE records SET payload = json_set(payload, ?, ?) WHERE key = ?", (path, value, key)
        )
        if changed.rowcount < 1:
            raise AssertionError(f"No stored record {key}")


def rewrite_catalog(index, change):
    """Change the stored catalog behind the engine, as a store of another version would hold it."""
    with closing(sqlite3.connect(index.store.path)) as conn, conn:
        ((document,),) = conn.execute("SELECT document FROM catalog")
        catalog = json.loads(document)
        change(catalog)
        changed = json.dumps(catalog)
        conn.execute("UPDATE catalog SET document = ?, version = 'rewritten'", (changed,))


def judged(code, name, release="26.06e", *, test_only=False, **parts):
    """An evaluation set for the hashing model: one question, with floors only a first hit passes.

    `code` may be a list. Not `test_only`, so a production build can be admitted with it.
    """
    floor = {"hit_at_5": 1.0, "mrr_at_10": 0.95}
    index = open_test_index(Path())
    document = {
        "format": 1,
        "version": "test-v1",
        "test_only": test_only,
        "releases": {"ncit": [release]},
        "model": {
            "provider": "hashing",
            "model": "hashing-128",
            "revision": "hashing-v1",
            "dimensions": 128,
            "similarity": "cosine",
        },
        "profile": PROFILE.digest,
        "ranking": json.loads(index.ranking.identity(index.store.ranking)),
        "floors": {"vector": floor, "hybrid": floor},
        "queries": [
            {
                "query": name,
                "category": "name",
                "expected": [code] if isinstance(code, str) else code,
            }
        ],
    }
    return evaluation_sets.read_set(json.dumps(document | parts).encode())


_WORDS = (
    "alpha",
    "bravo",
    "carbon",
    "delta",
    "ember",
    "fjord",
    "garnet",
    "harbor",
    "indigo",
    "jasper",
)


def synthetic_concepts(count):
    """Concepts whose names are distinct three-word combinations."""
    return [
        {
            "code": f"C{number}",
            "name": " ".join(_WORDS[number // step % 10] + str(step) for step in (1, 10, 100)),
            "terminology": "ncit",
            "version": "26.06e",
        }
        for number in range(count)
    ]
