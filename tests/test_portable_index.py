"""Local index operator behaviour without the server's optional dependencies."""

import json
import subprocess
import sys
import unittest

from index_cases import PackageIndexCase, index_payload, stored_rows

from nci_sip_mcp.indexing import LocalIndex


class PortableIndexTest(unittest.TestCase):
    def test_bm25_operates_with_optional_imports_blocked(self):
        script = """
import importlib.abc, json, sys, tempfile
from pathlib import Path
blocked = {'mcp', 'ncit_index', 'numpy', 'sentence_transformers'}
assert not blocked.intersection(sys.modules)
class BlockImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in blocked:
            raise RuntimeError('forbidden import: ' + fullname)
sys.meta_path.insert(0, BlockImports())
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.index_adapter import PageQuery
from nci_sip_mcp.indexing import open_index, stored_concept
with tempfile.TemporaryDirectory() as directory:
    index = open_index(Path(directory))
    provider = HashingEmbeddingProvider()
    inputs = [
        stored_concept(
            {'code': code, 'name': name, 'terminology': 'ncit', 'version': '26.06e'}, None
        )
        for code, name in [('C1', 'Neoplasm'), ('C2', 'Tumor')]
    ]
    index.upsert_concepts(inputs, None, provider)
    hits, total, manifest = index.search_page(PageQuery('Neoplasm', 10, 'bm25'), provider)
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
