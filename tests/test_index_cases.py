"""Package-owned index fixtures; no MCP transport, adapters or evaluation hooks."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ncit_index.embeddings import HashingEmbeddingProvider
from ncit_index.index import LocalIndex
from ncit_index.records import Concept

RAW_CONCEPTS = [
    {
        "code": "C40704",
        "name": "Receptor Tyrosine Kinase Inhibition",
        "terminology": "ncit",
        "version": "26.06e",
        "definitions": [{"definition": "Inhibition of receptor tyrosine kinase activity."}],
        "synonyms": [{"name": "RTK Inhibition", "source": "NCI"}],
        "properties": [{"type": "Semantic_Type", "value": "Molecular Function"}],
    },
    {
        "code": "C3262",
        "name": "Neoplasm",
        "terminology": "ncit",
        "version": "26.06e",
        "definitions": [{"definition": "A benign or malignant tissue growth."}],
        "synonyms": [{"name": "Tumor", "source": "NCI"}],
        "properties": [{"type": "Semantic_Type", "value": "Neoplastic Process"}],
    },
]


def index_payload(code, name=None, version="26.06e", **fields):
    return {
        "code": code,
        "name": name or f"Concept {code}",
        "terminology": "ncit",
        "version": version,
    } | fields


def stored_rows(rows, date=None):
    """Direct stored input. EVS shape and derivation are a separate MCP contract."""
    for raw in rows:
        yield Concept(
            raw["code"],
            raw["name"],
            "NCI Thesaurus",
            raw["terminology"],
            raw["version"],
            date,
            "2026-06-29T00:00:00Z",
            "active_cache",
            {name: raw[name] for name in ("definitions", "synonyms") if name in raw},
            raw,
        )


class PackageIndexCase(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.provider = HashingEmbeddingProvider()

    def build(self, concepts=RAW_CONCEPTS, date="2026-06-29", provider=None):
        index = LocalIndex(self.path)
        index.upsert_concepts(stored_rows(concepts, date), date, provider or self.provider)
        return index
