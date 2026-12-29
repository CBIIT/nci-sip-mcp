"""Local index operator behaviour without the server's optional dependencies."""

import json
import subprocess
import sys
import unittest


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
from nci_sip_mcp.index_adapter import LocalIndexAdapter, open_semantic_index
from nci_sip_mcp.indexing import PROFILE, SourceRelease, index_record
with tempfile.TemporaryDirectory() as directory:
    provider, release = HashingEmbeddingProvider(), SourceRelease('ncit', '26.06e')
    identity = {'terminology': 'ncit', 'version': '26.06e'}
    inputs = [
        index_record({'code': code, 'name': name} | identity, release)
        for code, name in [('C1', 'Neoplasm'), ('C2', 'Tumor')]
    ]
    open_semantic_index(Path(directory), provider).upsert_records(inputs, [release], PROFILE)
    hits, total, manifest = LocalIndexAdapter(Path(directory)).search_page(
        'Neoplasm', provider, 10, 'bm25')
    print(json.dumps([[(hit.concept.code, hit.score, hit.rank, hit.matched_on)
                      for hit in hits], total, manifest.release_version, manifest.concept_count]))
"""
        result = subprocess.run(  # noqa: S603 -- fixed script in the project interpreter
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [[["C1", 1.0, 1, "name"]], 1, "26.06e", 2])
