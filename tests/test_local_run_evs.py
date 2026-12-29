"""One monthly release check and one pinned sample at the Local run preparation boundary."""

import io
import json
import os
import runpy
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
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
                with (
                    patch.dict(
                        os.environ, {"GITHUB_OUTPUT": str(outputs), "RUNNER_TEMP": directory}
                    ),
                    patch("nci_sip_mcp.http_client._open", side_effect=replies) as opened,
                    redirect_stderr(io.StringIO()),
                    redirect_stdout(io.StringIO()),
                ):
                    runpy.run_module("scripts.local_run_evs", run_name="__main__")

                expected = (
                    "release=26.06e\nreachable=true\n"
                    if reachable
                    else "release=\nreachable=false\n"
                )
                self.assertEqual(outputs.read_text(), expected)
                self.assertEqual(self.requests(opened), self.expected_requests(reachable))
                self.assert_sample(snapshot, complete, metadata, concepts)

    @staticmethod
    def requests(opened):
        return [
            (call.args[0].get_method(), call.args[0].full_url) for call in opened.call_args_list
        ]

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
