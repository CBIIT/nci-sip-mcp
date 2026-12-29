"""One monthly release check and one pinned sample at the Local run preparation boundary."""

import io
import json
import os
import runpy
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import URLError

from fakes import FakeResponse, concept, terminology_row

BASE = "https://api-evsrest.nci.nih.gov"
METADATA = "/api/v1/metadata/terminologies"
CONCEPTS = "/api/v1/concept/ncit_26.06e"
SAMPLE_CODES = ("C3262", "C2991", "C40704", "C153397", "C116938")


def response(payload):
    return FakeResponse(json.dumps(payload).encode())


class LocalRunEVSTest(unittest.TestCase):
    def test_one_monthly_probe_exports_the_release_and_captures_its_pinned_sample(self):
        metadata = [terminology_row()]
        concepts = [concept(code) for code in reversed(SAMPLE_CODES)]
        cases = (
            ("usable", [response(metadata), response(concepts)], True, True),
            ("unavailable", [URLError("offline")], False, False),
            (
                "invalid",
                [response([terminology_row("26.06e\nreachable=true")])],
                False,
                False,
            ),
            ("sample unavailable", [response(metadata), URLError("offline")], True, False),
            ("missing code", [response(metadata), response(concepts[:-1])], True, False),
            (
                "sample HTML",
                [response(metadata), FakeResponse(b"<html>Unavailable</html>")],
                True,
                False,
            ),
            ("sample broken JSON", [response(metadata), FakeResponse(b"[{broken")], True, False),
        )
        for case, replies, reachable, complete in cases:
            with self.subTest(case=case), TemporaryDirectory() as directory:
                outputs = Path(directory) / "outputs"
                snapshot = Path(directory) / "local-evs-sample"
                attempts = self.run_preflight(outputs, replies)

                expected = (
                    "release=26.06e\nreachable=true\n"
                    if reachable
                    else "release=\nreachable=false\n"
                )
                self.assertEqual(outputs.read_text(), expected)
                self.assertEqual(
                    [(req.get_method(), req.full_url) for _, req in attempts],
                    self.expected_requests(reachable),
                )
                ids = [req.get_header("X-correlation-id") for _, req in attempts]
                with self.subTest(contract="correlation"):
                    self.assertTrue(ids[0])
                    self.assertEqual(ids, [ids[0]] * len(attempts))
                if reachable:
                    self.assertGreaterEqual(attempts[1][0] - attempts[0][0], 5)
                self.assert_sample(snapshot, complete, metadata, concepts)

    @staticmethod
    def run_preflight(outputs, replies):
        elapsed = 0
        attempts = []
        respond = Mock(side_effect=replies)

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        def open_request(request, timeout):
            attempts.append((elapsed, request))
            return respond(request, timeout)

        with (
            patch.dict(
                os.environ, {"GITHUB_OUTPUT": str(outputs), "RUNNER_TEMP": str(outputs.parent)}
            ),
            patch("nci_sip_mcp.http_client._open", open_request),
            patch("time.sleep", advance),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            runpy.run_module("scripts.local_run_evs", run_name="__main__")
        return attempts

    @staticmethod
    def expected_requests(reachable):
        expected = [("GET", BASE + METADATA + "?terminology=ncit&latest=true&tag=monthly")]
        if reachable:
            expected.append(
                (
                    "GET",
                    BASE + CONCEPTS + "?list=C3262%2CC2991%2CC40704%2CC153397%2CC116938"
                    "&include=summary%2Cdefinitions%2Csynonyms%2Cproperties",
                )
            )
        return expected

    def assert_sample(self, snapshot, complete, metadata, concepts):
        if complete:
            for path, payload in ((METADATA, metadata), (CONCEPTS, concepts)):
                self.assertEqual(json.loads((snapshot / path.lstrip("/")).read_text()), payload)
        else:
            self.assertFalse(snapshot.exists())
