import io
import json
import os
import socket
import sys
import threading
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from hashlib import sha256
from http.server import HTTPServer
from pathlib import Path
from typing import override
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from index_cases import activate_sample, judged, open_test_index

from fakes import Handler, MCPSessionTestCase, Reply, concept, terminology_row
from nci_sip_mcp.cli import main
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context

RELEASE = "26.09d"
DATE = "2026-09-28"
MIRROR_SETTING = "NCI_SIP_EVS_FTP_URL"
ARCHIVE = "Thesaurus.OWL.zip"
MEMBER = "Thesaurus.owl"
FIXTURE = Path(__file__).with_name("fixtures") / "ncit-26.09d-excerpt.owl"
CALIBRATION_CODE = "C40704"
CALIBRATION_NAME = "Receptor Tyrosine Kinase Inhibition"
MULTI_RETIRED_NAME = "Lymphoma/Leukemia by Kiel Classification (Antiquated)"
REST_TERMINOLOGIES = "/rest/api/v1/metadata/terminologies"
ZIP = {"Content-Type": "application/zip"}
HTML = Reply(
    body=b"<html><title>Page not found</title></html>",
    headers={
        "Content-Type": "text/html",
    },
)


def archive_path(release):
    return f"/mirror/archive/{release}_Release/{ARCHIVE}"


def zip_owl(owl, member=MEMBER, *others):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for name in (member, *others):
            archive.writestr(ZipInfo(name), owl, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def corrupted(archive):
    """The archive with one byte flipped inside its compressed member, its headers intact."""
    data = bytearray(archive)
    data[30 + len(MEMBER) + 1] ^= 0xFF
    return bytes(data)


def misordered(owl):
    """The first axiom of C104597 moved after the last class, away from its own class."""
    start = owl.index(b"    <owl:Axiom>")
    end = owl.index(b"</owl:Axiom>", start) + len(b"</owl:Axiom>\n")
    return owl[:start] + owl[end:].replace(b"</rdf:RDF>", owl[start:end] + b"</rdf:RDF>")


def duplicated(owl):
    start = owl.index(
        b'    <owl:Class rdf:about="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C40704">'
    )
    end = owl.index(b"</owl:Class>", start) + len(b"</owl:Class>\n")
    return owl.replace(b"</rdf:RDF>", owl[start:end] + b"</rdf:RDF>")


class MirrorHandler(Handler):
    @override
    def do_GET(self):
        self.server.requests.append(self.path)
        path = self.path.partition("?")[0]
        self.write_reply(self.server.replies.get(path, HTML))


class ReleaseArchiveTest(MCPSessionTestCase):
    def setUp(self):
        super().setUp()
        self.index = open_test_index(self.settings.data_dir)
        self.working = activate_sample(self.index, [concept("C3262", "Working index")]).build_id
        self.owl = FIXTURE.read_bytes()
        self.archive = zip_owl(self.owl)
        self.mirror = self.enterContext(HTTPServer(("127.0.0.1", 0), MirrorHandler))
        self.mirror.requests = []
        self.mirror.replies = {archive_path(RELEASE): Reply(body=self.archive, headers=ZIP)}
        thread = threading.Thread(target=self.mirror.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.mirror.shutdown)
        self.configure_cli(self.mirror.server_port)
        self.enterContext(
            patch(
                "nci_sip_mcp.indexing.production_set",
                return_value=judged(CALIBRATION_CODE, CALIBRATION_NAME, release=RELEASE),
            )
        )

    def configure_cli(self, port):
        address = f"http://127.0.0.1:{port}"
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
                    "NCI_SIP_EVS_BASE_URL": address + "/rest",
                    "NCI_SIP_EVS_MAX_ATTEMPTS": "1",
                    MIRROR_SETTING: address + "/mirror",
                    "no_proxy": "127.0.0.1",
                },
                clear=True,
            )
        )
        connect = socket.create_connection

        def loopback_only(target, *args, **kwargs):
            if target != ("127.0.0.1", port):
                raise AssertionError(f"Unexpected upstream connection; expected loopback:{port}")
            return connect(target, *args, **kwargs)

        self.enterContext(patch("socket.create_connection", side_effect=loopback_only))
        self.enterContext(patch("nci_sip_mcp.cli.configure_logging"))

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "argv", ["nci-sip-mcp", *args]),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            try:
                status = main()
            except SystemExit as error:
                status = error.code
        return status, json.loads(stdout.getvalue() or "{}"), stderr.getvalue()

    def succeeded(self, *args):
        status, body, stderr = self.cli(*args)
        self.assertEqual(status, 0, (body, stderr))
        return body

    def build(self, *options, release=RELEASE):
        return self.cli("index-build", "--release", release, *options)

    def built(self):
        return self.succeeded("index-build", "--release", RELEASE)

    def builds(self):
        return {row["build_id"]: row["active"] for row in self.succeeded("index-builds")["builds"]}

    def refused(self):
        stored = self.index.list_builds()
        status, body, stderr = self.build()
        self.assertEqual((status, self.index.list_builds()), (1, stored), (body, stderr))
        return body["error"]

    def assert_rejected(self, *options, release=RELEASE):
        stored = self.index.list_builds()
        status, body, stderr = self.build(*options, release=release)
        self.assertEqual(self.index.list_builds(), stored)
        self.assertEqual(status, 1, (body, stderr))
        return body["error"]["message"]

    def indexed(self, name):
        result = self.succeeded("search", name, "--mode", "bm25", "--limit", "1", "--include-raw")
        (hit,) = result["hits"]
        return hit["concept"]

    def test_build_fetches_the_named_archive_and_waits_for_explicit_activation(self):
        body = self.built()
        candidate = body["buildId"]
        self.assertEqual((body["manifest"]["version"], body["manifest"]["concepts"]), (RELEASE, 7))
        self.assertEqual(self.builds(), {self.working: True, candidate: False})
        self.succeeded("index-activate", candidate)
        self.assertEqual(self.builds(), {self.working: False, candidate: True})
        self.assertEqual(
            [path for path in self.mirror.requests if path.startswith("/mirror/")],
            [archive_path(RELEASE)],
            f"mirror at {self.mirror.server_address!r}",
        )

    def test_html_or_invalid_zip_is_not_a_release_and_does_not_write_a_build(self):
        for requested, reply in (
            ("26.08d", None),
            (RELEASE, Reply(body=b"not a zip", headers=ZIP)),
            (RELEASE, Reply(body=self.archive[:-20], headers=ZIP)),
        ):
            with self.subTest(
                release=requested, reply_bytes=None if reply is None else len(reply.body)
            ):
                if reply is not None:
                    self.mirror.replies[archive_path(requested)] = reply
                message = self.assert_rejected(release=requested)
                self.assertIn(requested, message)
                self.assertRegex(message.lower(), r"not .*under that name")

    def test_damaged_or_unsafe_archive_contents_are_refused_before_any_build(self):
        owl = self.owl
        unstated = owl.replace(
            b"<owl:annotatedTarget>Emotional Well-Being</owl:annotatedTarget>",
            b"<owl:annotatedTarget>Stated nowhere</owl:annotatedTarget>",
        )
        doctype = owl.replace(b"<rdf:RDF", b'<!DOCTYPE rdf:RDF [<!ENTITY a "a">]>\n<rdf:RDF', 1)
        bounds = "nci_sip_mcp.release_archive"
        cases = (
            ("corrupt member", corrupted(self.archive), None, "not_found", "not a complete ZIP"),
            ("other member", zip_owl(owl, "Other.owl"), None, "not_found", "alone"),
            ("extra member", zip_owl(owl, MEMBER, "Other.owl"), None, "not_found", "alone"),
            ("member bound", self.archive, "MAX_MEMBER_BYTES", "not_found", "exceeds 100 bytes"),
            ("archive bound", self.archive, "MAX_ARCHIVE_BYTES", "bound_exceeded", "100"),
            ("document type", zip_owl(doctype), None, "upstream_unavailable", "document type"),
            ("twice", zip_owl(duplicated(owl)), None, "upstream_unavailable", "C40704 appears"),
            ("axiom order", zip_owl(misordered(owl)), None, "upstream_unavailable", "follow"),
            ("unstated", zip_owl(unstated), None, "upstream_unavailable", "does not state"),
        )
        for name, archive, bound, code, reason in cases:
            bounded = patch(f"{bounds}.{bound}", 100) if bound else nullcontext()
            with self.subTest(name), bounded:
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=archive, headers=ZIP)
                error = self.refused()
                self.assertEqual(error["code"], code, error)
                self.assertIn(reason, error["message"])

    def test_archive_cannot_claim_to_be_a_different_release(self):
        requested = "26.12d"
        self.mirror.replies[archive_path(requested)] = Reply(body=self.archive, headers=ZIP)
        message = self.assert_rejected(release=requested)
        self.assertIn(requested, message)
        self.assertIn(RELEASE, message)
        self.assertRegex(message.lower(), r"mismatch|does not match|declares?")

    def test_archive_digest_is_recorded_without_an_expected_value(self):
        result = self.built()
        self.assertEqual(
            result["manifest"]["provenance"].get("sha256"), sha256(self.archive).hexdigest()
        )

    def test_expected_digest_refuses_other_bytes_and_accepts_matching_bytes(self):
        wrong_digest = sha256(b"not the release archive").hexdigest()
        error = self.assert_rejected("--sha256", wrong_digest)
        self.assertRegex(error.lower(), r"sha-256|sha256")
        self.assertRegex(error.lower(), r"does not match|mismatch")

        actual = sha256(self.archive).hexdigest()
        accepted = self.succeeded("index-build", "--release", RELEASE, "--sha256", actual)
        self.assertEqual(self.builds(), {self.working: True, accepted["buildId"]: False})

    def test_invalid_archive_address_is_refused_at_cli_startup(self):
        with patch.dict(os.environ, {MIRROR_SETTING: "file:///unapproved/mirror"}):
            status, body, stderr = self.cli("index-builds")
        self.assertEqual(status, 1, (body, stderr))
        error = body["error"]
        self.assertEqual(
            (error["code"], error["details"]["parameter"]), ("invalid_request", MIRROR_SETTING)
        )

    def test_raw_read_preserves_file_evidence_and_names_its_origin(self):
        self.succeeded("index-activate", self.built()["buildId"])
        hit = self.indexed("Overall Emotional Well-Being Question")
        provenance, raw = hit["provenance"], hit["raw"]
        self.assertEqual(hit["code"], "C104597")
        self.assertEqual(provenance.get("archive", "").rsplit("/", 1)[-1], ARCHIVE)
        self.assertEqual(provenance.get("member"), MEMBER)
        self.assertEqual(
            provenance["release"],
            {
                "terminology": "ncit",
                "identifier": RELEASE,
                "date": DATE,
            },
        )
        self.assertFalse({"leaf", "conceptStatus"} & raw.keys(), raw)
        self.assertNotIn("DEFAULT", json.dumps(raw))
        self.assertIn("caDSR", json.dumps(raw))
        synonyms = hit["evidence"]["synonyms"]
        self.assertIn(
            ("Emotional Well-Being", "SY", "NCI"),
            [(row["name"], row.get("term_type"), row.get("source")) for row in synonyms],
        )

        definitions = self.indexed("Telangiectasia")["evidence"]["definitions"]
        self.assertCountEqual(
            [(row["definition"], row.get("source")) for row in definitions],
            [
                (
                    (
                        "Local dilatation of small vessels resulting in red discoloration of the "
                        "skin or mucous membranes."
                    ),
                    "NCI",
                ),
                (
                    (
                        "Telangiectasia, also known as Spider veins or thread veins, are prominent "
                        "clusters of small, damaged blood vessels visible in the skin. They appear "
                        "as thin red, blue, or purple lines."
                    ),
                    "NCI",
                ),
            ],
        )

    def test_statuses_follow_file_order_and_deprecation_alone_does_not_retire(self):
        # A derivative to distinguish checking P310 from checking owl:deprecated or sorting.
        original = b"\n".join(
            b"        <P310>" + value + b"</P310>"
            for value in (b"Header_Concept", b"Obsolete_Concept", b"Retired_Concept")
        )
        reordered = b"\n".join(
            b"        <P310>" + value + b"</P310>"
            for value in (
                b"Obsolete_Concept",
                b"Retired_Concept",
                b"Header_Concept",
                b"Obsolete_Concept",
            )
        )
        self.assertEqual(self.owl.count(original), 1)
        retirement_label = f"        <rdfs:label>{MULTI_RETIRED_NAME}</rdfs:label>".encode()
        deprecated = (
            b'\n        <owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">'
            b"true</owl:deprecated>"
        )
        self.assertEqual(self.owl.count(retirement_label + deprecated), 1)
        variant = self.owl.replace(original, reordered).replace(
            retirement_label + deprecated, retirement_label
        )
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(variant), headers=ZIP)
        build = self.built()
        with self.subTest("deprecation count"):
            self.assertEqual(build.get("deprecatedWithoutRetiredStatus"), 1)
        self.succeeded("index-activate", build["buildId"])
        for name, active, status_fields in (
            (CALIBRATION_NAME, True, {}),
            ("Treatment", False, {"status": "Retired_Concept"}),
            ("Leukemia (Antiquated)", True, {"statuses": ["Header_Concept", "Obsolete_Concept"]}),
            (
                MULTI_RETIRED_NAME,
                False,
                {"statuses": ["Obsolete_Concept", "Retired_Concept", "Header_Concept"]},
            ),
            ("Retired Concept 2003", True, {}),
        ):
            with self.subTest(name=name):
                row = self.indexed(name)
                self.assertIs(row["active"], active)
                self.assertEqual(
                    {key: row[key] for key in ("status", "statuses") if key in row}, status_fields
                )
        with self.subTest("deprecation mark"):
            self.assertIs(self.indexed("Retired Concept 2003")["raw"].get("deprecated"), True)

    def test_mcp_retired_search_includes_a_concept_with_retirement_not_first(self):
        self.succeeded("index-activate", self.built()["buildId"])
        statuses = ["Header_Concept", "Obsolete_Concept", "Retired_Concept"]
        metadata = terminology_row(RELEASE, DATE) | {
            "metadata": {"retiredStatusValue": "Retired_Concept", "conceptStatuses": statuses}
        }
        self.mirror.replies[REST_TERMINOLOGIES] = Reply(
            body=json.dumps([metadata]).encode(), headers={"Content-Type": "application/json"}
        )
        self.settings = Settings.from_env()
        self.context = Context(self.settings)
        response = self.session(
            lambda client: client.call_tool(
                "search_concepts",
                {
                    "terminology": "ncit",
                    "release": RELEASE,
                    "query": "Leukemia",
                    "mode": "semantic",
                    "retired": "only",
                    "limit": 10,
                },
            )
        )
        self.assertFalse(response.is_error, response.structured_content)
        hits = response.structured_content["results"]
        self.assertCountEqual(
            [(row["concept"]["code"], row["concept"]["active"]) for row in hits],
            [("C15368", False), ("C27267", False)],
        )

    def test_successful_file_build_does_not_contact_evs_rest(self):
        status, body, stderr = self.build()
        self.assertEqual([path for path in self.mirror.requests if path.startswith("/rest/")], [])
        self.assertEqual(status, 0, (body, stderr))
        self.assertEqual(body["manifest"]["version"], RELEASE)
