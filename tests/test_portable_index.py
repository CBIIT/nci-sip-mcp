"""Index package behaviour without MCP, its adapters or its audit logger."""

import json
import subprocess
import sys
import unittest

from ncit_index.index import LocalIndex
from test_index_cases import PackageIndexCase, index_payload, stored_rows


class PortablePackageTest(unittest.TestCase):
    def test_bm25_operates_with_server_and_optional_imports_blocked(self):
        script = """
import importlib, importlib.abc, json, pkgutil, sys, tempfile
from pathlib import Path
class BlockImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'nci_sip_mcp', 'mcp', 'numpy', 'sentence_transformers'}:
            raise RuntimeError('forbidden import: ' + fullname)
sys.meta_path.insert(0, BlockImports())
import ncit_index
for module in pkgutil.walk_packages(ncit_index.__path__, ncit_index.__name__ + '.'):
    importlib.import_module(module.name)
from ncit_index.index import LocalIndex
from ncit_index.records import Concept
from dataclasses import replace
from ncit_index.embeddings import HashingEmbeddingProvider
with tempfile.TemporaryDirectory() as directory:
    index = LocalIndex(Path(directory))
    concept = Concept('C1', 'Neoplasm', 'NCI Thesaurus', 'ncit', '26.06e', None,
                      '2026-06-29T00:00:00Z', 'active_cache')
    provider = HashingEmbeddingProvider()
    inputs = [concept, replace(concept, code='C2', preferred_name='Tumor')]
    index.upsert_concepts(inputs, None, provider)
    hits, total, manifest = index.search_page('Neoplasm', provider, mode='bm25')
    print(json.dumps([[(hit.concept.code, hit.score, hit.rank, hit.matched_on)
                      for hit in hits], total, manifest.release_version, manifest.concept_count]))
"""
        result = subprocess.run(  # noqa: S603 -- fixed script in the project interpreter
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [[["C1", 1.0, 1, "name"]], 1, "26.06e", 2])


class PackageBuildEventsTest(PackageIndexCase):
    def test_embedding_progress_counts_every_sixteenth_batch_including_partial(self):
        for count, reported in ((960, []), (1023, [1023]), (1025, [1024])):
            with self.subTest(count=count):
                events = []
                index = LocalIndex(
                    self.path,
                    on_event=lambda name, item, events=events: events.append((name, item)),
                )
                manifest = index.build(
                    stored_rows(index_payload(f"C{i}") for i in range(1, count + 1)),
                    None,
                    self.provider,
                )
                self.assertEqual(
                    [item for name, item in events if name == "index_embedding_progress"],
                    [
                        {"build_id": manifest.build_id, "concepts": concepts, "batches": 16}
                        for concepts in reported
                    ],
                )
