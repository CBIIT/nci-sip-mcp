"""Publish the Local run release check and capture its pinned NCIt sample."""

import json
import os
import sys
import time
from pathlib import Path

from nci_sip_mcp.config import DEFAULT_EVS_BASE_URL
from nci_sip_mcp.errors import PlatformError, correlated
from nci_sip_mcp.evs import (
    TERMINOLOGIES_PATH,
    EVSClient,
    EVSError,
    EVSResponseError,
    concept_path,
    concepts_by_code,
)
from nci_sip_mcp.http_client import UpstreamError
from nci_sip_mcp.release import ReleaseContext, select_evs_release
from nci_sip_mcp.traffic_identity import product_user_agent

# The codes from the documented index-sample command that the matrix runs unchanged.
SAMPLE_CODES = ("C3262", "C2991", "C40704", "C153397", "C116938")


def _publish_release(release: str) -> None:
    reachable = "true" if release else "false"
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
        outputs.write(f"release={release}\nreachable={reachable}\n")


def _capture_sample(
    client: EVSClient, release: ReleaseContext, metadata: list[dict[str, object]]
) -> None:
    concepts = client.get_concepts_by_codes(SAMPLE_CODES, release)
    if len(concepts_by_code(concepts, SAMPLE_CODES)) != len(SAMPLE_CODES):
        raise EVSResponseError("EVS omitted a code from the Local run sample")
    sample = Path(os.environ["RUNNER_TEMP"]) / "local-evs-sample"
    # Mirror the EVS paths for the matrix's existing loopback HTTP server. The matrix
    # also checks the query parameters in the recorder log; http.server ignores them.
    for path, rows in (
        (TERMINOLOGIES_PATH, metadata),
        (concept_path(release.pinned_terminology), concepts),
    ):
        target = sample / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(rows), encoding="utf-8")


@correlated()
def main() -> None:
    client = EVSClient(DEFAULT_EVS_BASE_URL, user_agent=product_user_agent(), max_attempts=1)
    try:
        metadata = client.get_terminologies("ncit", latest=True, tag="monthly")
        release = select_evs_release(metadata, "ncit", "monthly")
    except EVSError, UpstreamError, PlatformError:
        # Server rows judge this output; an upstream outage must not block documentation rows.
        sys.stderr.write("::warning::EVS did not provide a usable monthly NCIt release.\n")
        _publish_release("")
        return

    _publish_release(release.version)
    sys.stdout.write(f"Monthly NCIt release: {release.version}\n")
    time.sleep(5)  # Minimum interval between live requests (AGENTS.md).
    try:
        _capture_sample(client, release, metadata)
    except EVSError, UpstreamError, PlatformError:
        # Index rows require the artifact. Server-only rows only require the release check.
        sys.stderr.write("::warning::EVS did not provide the pinned NCIt sample.\n")


if __name__ == "__main__":
    main()
