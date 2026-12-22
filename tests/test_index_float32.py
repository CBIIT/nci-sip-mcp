"""Legacy EVS payloads, vector integrity, and the MCP model adapter."""

import json
import sqlite3
import struct
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from index_cases import PackageIndexCase
from index_cases import stored_rows as normalized

from fakes import concept, schema_five
from nci_sip_mcp.context import HashingEmbeddingProvider, SentenceTransformersProvider
from nci_sip_mcp.index_adapter import PageQuery
from nci_sip_mcp.indexing import IndexManifest, LocalIndex
from nci_sip_mcp.invocation import IndexCompatibilityError, IndexStorageError


class Float32MigrationTest(PackageIndexCase):
    def test_schema_five_keeps_the_active_manifest_and_raw_evs_payload(self):
        build = "a" * 32
        raw = concept("C1", "Alpha", active=False, conceptStatus="retired-test")
        item = next(normalized([raw]))
        path = self.path / "nci_si.sqlite3"
        manifest = IndexManifest(
            "ncit",
            "26.06e",
            None,
            self.provider.name,
            self.provider.model,
            1,
            "2026-10-05T00:00:00Z",
            str(path),
            self.provider.dimensions,
            True,
            build,
        )
        with closing(sqlite3.connect(path)) as conn, conn:
            schema_five(conn)
            conn.execute(
                "INSERT INTO manifests VALUES (?, ?, 1, 'complete')",
                (build, json.dumps(manifest.to_dict())),
            )
            conn.execute(
                "INSERT INTO concepts VALUES (?, ?, ?, ?)",
                (build, item.code, json.dumps(item.to_stored()), "alpha"),
            )
            conn.execute(
                "CREATE VIRTUAL TABLE fts_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa "
                "USING fts5(code UNINDEXED, kind UNINDEXED, text, tokenize='unicode61')"
            )
            field = conn.execute(
                "INSERT INTO fields(build_id, code, kind, text, vector) "
                "VALUES (?, ?, 'name', ?, ?)",
                (
                    build,
                    item.code,
                    item.preferred_name,
                    json.dumps(self.provider.embed(["Alpha"])[0]),
                ),
            )
            conn.execute(
                "INSERT INTO fts_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa(rowid, code, kind, text) "
                "VALUES (?, ?, 'name', ?)",
                (field.lastrowid, item.code, item.preferred_name),
            )
        index = LocalIndex(self.path)
        active, cached = index.get_concept_snapshot("C1")
        self.assertEqual(active, manifest)
        self.assertEqual(cached.raw, raw)
        with index._connect() as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertIsNone(
                conn.execute("SELECT name FROM sqlite_master WHERE name = 'vector_lsh'").fetchone()
            )


class VectorIntegrityTest(PackageIndexCase):
    def test_cosine_ranking_ignores_unequal_stored_vector_magnitudes(self):
        provider = HashingEmbeddingProvider(dimensions=2)
        values = {"Alpha": [1.0, 0.0], "Beta": [10.0, 10.0], "query": [1.0, 0.0]}
        with patch.object(
            provider, "embed", side_effect=lambda texts: [values[text] for text in texts]
        ):
            index = LocalIndex(self.path)
            index.upsert_concepts(
                normalized([concept("C1", "Alpha"), concept("C2", "Beta")]), None, provider
            )
            hits = index.search("query", provider, mode="vector")
        self.assertEqual([hit.concept.code for hit in hits], ["C1", "C2"])
        self.assertGreater(hits[0].score, hits[1].score)

    def test_unstorable_embeddings_cannot_replace_the_active_build(self):
        index = self.build()
        active = index.get_active_manifest()
        for value in (float("nan"), 1e39):
            with (
                self.subTest(value=value),
                patch.object(
                    self.provider,
                    "embed",
                    side_effect=lambda texts, value=value: [[value] * 128 for _ in texts],
                ),
                self.assertRaises(IndexCompatibilityError),
            ):
                index.upsert_concepts(normalized([concept("C99", "New")]), None, self.provider)
            self.assertEqual(index.get_active_manifest(), active)
            self.assertIsNone(index.get_concept_snapshot("C99")[1])

    def test_vector_page_offset_reaches_the_last_concept(self):
        provider = HashingEmbeddingProvider(dimensions=2)
        with patch.object(provider, "embed", side_effect=lambda texts: [[0.0, 1.0] for _ in texts]):
            index = LocalIndex(self.path)
            index.upsert_concepts(
                normalized([concept(f"C{i:05}", "Other") for i in range(300)]),
                None,
                provider,
            )
        with patch.object(provider, "embed", return_value=[[1.0, 0.0]]):
            hits, total, _ = index.search_page(
                PageQuery("query", 10, "vector", offset=299), provider
            )
        self.assertEqual(total, 300)
        self.assertEqual([hit.concept.code for hit in hits], ["C00299"])

    def test_malformed_or_nonfinite_vector_blobs_fail_without_a_ranking(self):
        index = self.build([concept("C1", "Alpha kinase")])
        with index._connect() as conn:
            kinds, vector = conn.execute("SELECT kinds, vector FROM concept_vectors").fetchone()
        bad_length = "Stored vector length"
        # Same-length TEXT distinguishes the type guards from the byte-count check.
        cases = (
            ("text kinds", "vector", "x" * len(kinds), vector, bad_length),
            ("integer kinds", "vector", 1, vector, bad_length),
            ("text vector", "vector", kinds, "x" * len(vector), bad_length),
            ("integer vector", "vector", kinds, 1, bad_length),
            ("short vector", "hybrid", kinds, vector[:-1], bad_length),
            (
                "nonfinite vector",
                "hybrid",
                kinds,
                struct.pack("<f", float("nan")) + vector[4:],
                "Stored vectors contain non-finite values",
            ),
        )
        for label, mode, stored_kinds, stored_vector, error in cases:
            with self.subTest(label):
                with index._connect() as conn:
                    conn.execute(
                        "UPDATE concept_vectors SET kinds = ?, vector = ? WHERE code = ?",
                        (stored_kinds, stored_vector, "C1"),
                    )
                query = "Alpha kinase" if mode == "vector" else "kinase"
                with self.assertRaisesRegex(IndexStorageError, error):
                    index.search(query, self.provider, mode=mode)

    def test_nonfinite_query_embedding_is_rejected(self):
        index = self.build()
        with (
            patch.object(self.provider, "embed", return_value=[[float("inf")] * 128]),
            self.assertRaises(IndexCompatibilityError),
        ):
            index.search("kinase", self.provider)

    def test_float64_provider_rounds_consistently_before_ranking(self):
        provider = HashingEmbeddingProvider(dimensions=2)
        values = {"Alpha": [1.0, 2.0 + 1e-8], "Beta": [1.0, 2.0], "query": [1.0, 0.0]}
        with patch.object(
            provider, "embed", side_effect=lambda texts: [values[text] for text in texts]
        ):
            index = LocalIndex(self.path)
            index.upsert_concepts(
                normalized([concept("C1", "Alpha"), concept("C2", "Beta")]), None, provider
            )
            hits = index.search("query", provider, mode="vector")
        self.assertEqual([hit.concept.code for hit in hits], ["C1", "C2"])
        self.assertEqual(hits[0].score, hits[1].score)


class ArrayVectorTest(PackageIndexCase):
    """The MCP model adapter hands packed float32 vectors to the index writer."""

    def test_sentence_transformer_returns_float32_arrays_and_build_persists_their_bytes(self):
        encoded = {"Alpha": [0.25, -0.5, 1.0], "Beta": [0.125, 0.0, -2.0]}
        model = self.path / "model"
        model.mkdir()
        (model / "config.json").write_text("{}", encoding="utf-8")

        def encode(texts, **_options):
            return np.array([encoded[text] for text in texts], dtype=np.float64)

        def load_model(_path, *, local_files_only):
            if not local_files_only:
                raise AssertionError("Expected the local model")
            return SimpleNamespace(encode=encode)

        with patch("nci_sip_mcp.context._sentence_transformer", return_value=load_model):
            provider = SentenceTransformersProvider(str(model), local_files_only=True)
        rows = provider.embed(["Alpha", "Beta"])
        self.assertEqual([getattr(row, "dtype", None) for row in rows], [np.dtype("<f4")] * 2)
        index = self.build([concept("C1", "Alpha"), concept("C2", "Beta")], provider=provider)
        with index._connect() as conn:
            self.assertEqual(
                [
                    tuple(row)
                    for row in conn.execute(
                        "SELECT code, vector FROM concept_vectors ORDER BY code"
                    )
                ],
                [
                    ("C1", struct.pack("<3f", 0.25, -0.5, 1.0)),
                    ("C2", struct.pack("<3f", 0.125, 0.0, -2.0)),
                ],
            )
