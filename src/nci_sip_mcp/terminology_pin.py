"""Read the packaged first-party Git reference without importing the engine."""

import re
import tomllib
from pathlib import Path

NAME = "terminology-semantic-index"
REPOSITORY = "https://github.com/hniedner/terminology-semantic-index"
MANIFEST = Path(__file__).with_name("terminology-index.toml")
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")


def read_commit(manifest: Path = MANIFEST) -> str:
    """Return the exact Git commit authorized for this distribution."""
    record = tomllib.loads(manifest.read_text(encoding="utf-8"))
    commit = record.get("commit")
    if record.get("repository") != REPOSITORY:
        raise ValueError(f"{manifest.name}: unsupported terminology index origin")
    if not isinstance(commit, str) or FULL_COMMIT.fullmatch(commit) is None:
        raise ValueError(f"{manifest.name}: terminology index needs a full Git commit")
    return commit


def requirement(commit: str) -> str:
    """Encode a commit already validated by the packaged pin reader."""
    return f"{NAME} @ git+{REPOSITORY}@{commit}"
