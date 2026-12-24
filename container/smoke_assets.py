"""Make a tiny external test model and sample index, entirely offline."""

import json
import os
from pathlib import Path
from unittest.mock import patch

from sentence_transformers import SentenceTransformer
from sentence_transformers.sentence_transformer.modules import BoW

from nci_sip_mcp.config import configure_logging
from nci_sip_mcp.context import SentenceTransformersProvider
from nci_sip_mcp.index_adapter import LocalIndexAdapter, open_semantic_index
from nci_sip_mcp.indexing import PROFILE, SourceRelease, index_record

root = Path("/assets")
configure_logging("INFO")
if os.geteuid() == 0:
    raise RuntimeError("Smoke must run as the image's unprivileged user")
try:
    Path("/root-write-probe").write_text("must fail")
except OSError:
    pass
else:
    raise RuntimeError("Container root filesystem is writable")
SentenceTransformer(modules=[BoW(["neoplasm", "cancer", "tumor"])]).save(str(root / "model"))
with patch("socket.socket.connect", side_effect=AssertionError("Model attempted network access")):
    provider = SentenceTransformersProvider(str(root / "model"), local_files_only=True)
    try:
        SentenceTransformersProvider(str(root / "missing-model"), local_files_only=True)
    except OSError, ValueError:
        pass  # Missing external assets must fail even with network calls forbidden.
    else:
        raise RuntimeError("Missing model unexpectedly loaded")
index = open_semantic_index(root / "data", provider)
raw = json.loads(Path("/concept.json").read_text())["response"]["body"]
release = SourceRelease(raw["terminology"], raw["version"])
for _ in range(2):
    index.upsert_records([index_record(raw, release)], [release], PROFILE)
results, _, manifest = LocalIndexAdapter(root / "data").search_page(
    "neoplasm", provider, limit=1, mode="vector"
)
if not results or results[0].concept.code != "C3262":
    raise RuntimeError("The externally loaded test model did not retrieve the fixture concept")
(root / "manifest.json").write_text(
    json.dumps(
        {"release_version": manifest.release_version, "embedding_revision": provider.revision}
    )
)
builds = sorted(build.manifest.build_id for build in index.list_builds())
(root / "builds.json").write_text(json.dumps(builds))
