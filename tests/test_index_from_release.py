import io
import json
import os
import socket
import sqlite3
import sys
import threading
from contextlib import closing, nullcontext, redirect_stderr, redirect_stdout
from errno import EINVAL, ENOSPC
from hashlib import sha256
from http.server import HTTPServer
from pathlib import Path
from typing import override
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_LZMA, ZIP_STORED, ZipFile, ZipInfo

from index_cases import activate_sample, judged, open_test_index

from fakes import Handler, MCPSessionTestCase, Reply, concept, terminology_row
from nci_sip_mcp.cli import main
from nci_sip_mcp.config import DEFAULT_EVS_FTP_URL, Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.http_client import RequestPolicyError
from nci_sip_mcp.request_policy import using_request_policy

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


def zip_owl(owl, member=MEMBER, *others, compression=ZIP_DEFLATED):
    output = io.BytesIO()
    with ZipFile(output, "w", compression=compression) as archive:
        for name in (member, *others):
            archive.writestr(ZipInfo(name), owl, compress_type=compression)
    return output.getvalue()


class TrackingSink(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.writes = 0

    def write(self, chunk):
        self.writes += 1
        return super().write(chunk)


def corrupted(archive):
    """The archive with one byte flipped inside its compressed member, its headers intact."""
    data = bytearray(archive)
    data[30 + len(MEMBER) + 1] ^= 0xFF
    return bytes(data)


def encrypted(archive):
    data = bytearray(archive)
    local = data.index(b"PK\x03\x04")
    central = data.index(b"PK\x01\x02")
    data[local + 6] |= 1
    data[central + 8] |= 1
    return bytes(data)


def unsupported_compression(archive):
    data = bytearray(archive)
    local = data.index(b"PK\x03\x04")
    central = data.index(b"PK\x01\x02")
    data[local + 8 : local + 10] = (99).to_bytes(2, "little")
    data[central + 10 : central + 12] = (99).to_bytes(2, "little")
    return bytes(data)


def unsupported_zip_version(archive):
    data = bytearray(archive)
    local = data.index(b"PK\x03\x04")
    central = data.index(b"PK\x01\x02")
    data[local + 4 : local + 6] = (99).to_bytes(2, "little")
    data[central + 6 : central + 8] = (99).to_bytes(2, "little")
    return bytes(data)


def invalid_directory_offset(archive):
    data = bytearray(archive)
    eocd = data.rindex(b"PK\x05\x06")
    data[eocd + 16 : eocd + 20] = (0xFFFFFFFF).to_bytes(4, "little")
    return bytes(data)


def misordered(owl):
    """The first axiom of C104597 moved after the last class, away from its own class."""
    start = owl.index(b"    <owl:Axiom>")
    end = owl.index(b"</owl:Axiom>", start) + len(b"</owl:Axiom>\n")
    return owl[:start] + owl[end:].replace(b"</rdf:RDF>", owl[start:end] + b"</rdf:RDF>")


def axiom_before_class(owl):
    start = owl.index(b"    <owl:Axiom>")
    end = owl.index(b"</owl:Axiom>", start) + len(b"</owl:Axiom>\n")
    axiom = owl[start:end]
    without_axiom = owl[:start] + owl[end:]
    insertion = without_axiom.index(b"    <owl:Class")
    return without_axiom[:insertion] + axiom + without_axiom[insertion:]


def late_property(owl):
    start = owl.index(
        b'    <owl:AnnotationProperty rdf:about="'
        b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#P108"
        b'">'
    )
    end = owl.index(b"</owl:AnnotationProperty>", start) + len(b"</owl:AnnotationProperty>\n")
    declaration = owl[start:end]
    without_declaration = owl[:start] + owl[end:]
    return without_declaration.replace(b"</rdf:RDF>", declaration + b"</rdf:RDF>")


class DenyArchiveRequest:
    def __init__(self):
        self.urls = []

    def request(self, request):
        self.urls.append(request.full_url)
        raise RequestPolicyError("authorization")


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


class MirrorServer(HTTPServer):
    @override
    def get_request(self):
        connection, address = super().get_request()
        self.connections.append(address)
        return connection, address


class ReleaseArchiveTest(MCPSessionTestCase):
    def setUp(self):
        super().setUp()
        self.index = open_test_index(self.settings.data_dir)
        self.working = activate_sample(self.index, [concept("C3262", "Working index")]).build_id
        self.owl = FIXTURE.read_bytes()
        self.archive = zip_owl(self.owl)
        self.mirror = self.enterContext(MirrorServer(("127.0.0.1", 0), MirrorHandler))
        self.mirror.connections = []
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
        self.assertEqual(status, 1, (body.get("error"), stderr))
        self.assertEqual(
            self.index.list_builds(), stored, "refused archive must not create a build"
        )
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

    def test_archive_build_with_an_unmatched_evaluation_set_stays_inactive(self):
        """Given a missing expected concept, then archive build fails and stays inactive."""
        with patch(
            "nci_sip_mcp.indexing.production_set",
            return_value=judged("C999999", "Absent target", release=RELEASE),
        ):
            status, body, stderr = self.build()

        self.assertEqual(status, 1, (body, stderr))
        self.assertEqual(body["error"]["code"], "internal_error", body)
        self.assertIn("did not pass its evaluation", body["error"]["message"])
        builds = self.builds()
        candidate_ids = set(builds) - {self.working}
        (candidate,) = candidate_ids
        self.assertIn(candidate, body["error"]["message"])
        self.assertFalse(builds[candidate])

        activation_status, activation, activation_stderr = self.cli("index-activate", candidate)

        self.assertEqual(activation_status, 1, (activation, activation_stderr))
        self.assertEqual(activation["error"]["code"], "internal_error", activation)
        self.assertIn("not passed an evaluation", activation["error"]["message"])
        self.assertEqual(self.builds(), {self.working: True, candidate: False})

    def test_archive_build_with_unmeasured_release_set_stays_inactive(self):
        """Given an evaluation set for another release, then it is not measured for the build."""
        with patch(
            "nci_sip_mcp.indexing.production_set",
            return_value=judged(CALIBRATION_CODE, CALIBRATION_NAME, release="26.11e"),
        ):
            status, body, stderr = self.build()

        self.assertEqual(status, 1, (body, stderr))
        self.assertEqual(body["error"]["code"], "internal_error", body)
        self.assertIn("not measured", body["error"]["message"].lower())
        builds = self.builds()
        candidate_ids = set(builds) - {self.working}
        (candidate,) = candidate_ids
        self.assertIn(candidate, body["error"]["message"])
        self.assertFalse(builds[candidate])

        activation_status, activation, activation_stderr = self.cli("index-activate", candidate)

        self.assertEqual(activation_status, 1, (activation, activation_stderr))
        self.assertEqual(activation["error"]["code"], "internal_error", activation)
        self.assertIn("not passed an evaluation", activation["error"]["message"])
        self.assertEqual(self.builds(), {self.working: True, candidate: False})

    def test_axiom_for_leftover_description_without_a_class_is_ignored(self):
        """Given a description and axiom without a class, then they add no concept."""
        build = self.built()

        self.assertEqual(build["manifest"]["concepts"], 7)
        self.assertEqual(self.builds(), {self.working: True, build["buildId"]: False})

    def test_description_reusing_a_class_identifier_refuses_the_archive(self):
        """Given a description with a class identifier, when built, then refuse the archive."""
        description = (
            b'    <rdf:Description rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C40704"
            b'">\n        <rdfs:label>Conflicting non-class description</rdfs:label>\n'
            b"    </rdf:Description>\n"
        )
        owl = self.owl.replace(b"</rdf:RDF>", description + b"</rdf:RDF>", 1)
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

        error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_matching_description_before_or_immediately_after_class_refuses_archive(self):
        """Given a matching description on either side, when built, then refuse the archive."""
        class_start = self.owl.index(
            b'    <owl:Class rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"
            b'">'
        )
        class_end = self.owl.index(b"</owl:Class>", class_start) + len(b"</owl:Class>")
        description = (
            b'    <rdf:Description rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"
            b'">\n        <rdfs:label>Conflicting class description</rdfs:label>\n'
            b"    </rdf:Description>\n"
        )
        cases = (
            ("before class", self.owl[:class_start] + description + self.owl[class_start:]),
            (
                "immediately after class",
                self.owl[:class_end] + b"\n" + description + self.owl[class_end:],
            ),
        )
        for placement, owl in cases:
            with self.subTest(placement=placement):
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_foreign_description_with_class_fragment_is_ignored_before_or_after_class(self):
        """Given a foreign description with a class fragment, when built, then keep the class."""
        class_start = self.owl.index(
            b'    <owl:Class rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"
            b'">'
        )
        class_end = self.owl.index(b"</owl:Class>", class_start) + len(b"</owl:Class>")
        description = (
            b'    <rdf:Description rdf:about="https://example.org/other#C104597">'
            b"\n        <rdfs:label>Unrelated ontology description</rdfs:label>\n"
            b"    </rdf:Description>\n"
        )
        cases = (
            ("before class", self.owl[:class_start] + description + self.owl[class_start:]),
            (
                "immediately after class",
                self.owl[:class_end] + b"\n" + description + self.owl[class_end:],
            ),
        )
        for placement, owl in cases:
            with self.subTest(placement=placement):
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                body = self.built()

                self.assertEqual(body["manifest"]["concepts"], 7)
                builds = self.builds()
                self.assertTrue(builds[self.working])
                self.assertFalse(builds[body["buildId"]])

    def test_class_nhc0_code_must_match_its_rdf_about_identifier(self):
        """Given a class whose NHC0 differs from rdf:about, when built, then refuse it."""
        class_and_code = (
            b'    <owl:Class rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"
            b'">\n        <NHC0>C104597</NHC0>'
        )
        self.assertEqual(self.owl.count(class_and_code), 1)
        owl = self.owl.replace(
            class_and_code,
            class_and_code.replace(b"<NHC0>C104597</NHC0>", b"<NHC0>C999999</NHC0>", 1),
            1,
        )
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

        error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_class_with_multiple_nhc0_literals_is_refused_in_either_order(self):
        """Given multiple NHC0 literals, when built, then refuse regardless of their order."""
        class_and_code = (
            b'    <owl:Class rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"
            b'">\n        <NHC0>C104597</NHC0>'
        )
        self.assertEqual(self.owl.count(class_and_code), 1)
        cases = (
            (
                "matching then conflicting",
                b"<NHC0>C104597</NHC0>\n        <NHC0>C999999</NHC0>",
            ),
            (
                "conflicting then matching",
                b"<NHC0>C999999</NHC0>\n        <NHC0>C104597</NHC0>",
            ),
        )
        for order, literals in cases:
            with self.subTest(order=order):
                owl = self.owl.replace(
                    class_and_code,
                    class_and_code.replace(b"<NHC0>C104597</NHC0>", literals, 1),
                    1,
                )
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_class_with_empty_duplicate_nhc0_is_refused_in_either_order(self):
        """Given an empty duplicate NHC0, when built, then refuse regardless of its order."""
        class_and_code = (
            b'    <owl:Class rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"
            b'">\n        <NHC0>C104597</NHC0>'
        )
        self.assertEqual(self.owl.count(class_and_code), 1)
        cases = (
            ("empty then valid", b"<NHC0></NHC0>\n        <NHC0>C104597</NHC0>"),
            ("valid then empty", b"<NHC0>C104597</NHC0>\n        <NHC0></NHC0>"),
        )
        for order, literals in cases:
            with self.subTest(order=order):
                owl = self.owl.replace(
                    class_and_code,
                    class_and_code.replace(b"<NHC0>C104597</NHC0>", literals, 1),
                    1,
                )
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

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

    def test_a_body_shorter_than_its_declared_length_is_an_incomplete_download(self):
        """Given a complete ZIP, when length is declared one byte larger, then import is refused."""
        self.mirror.replies[archive_path(RELEASE)] = Reply(
            body=self.archive, headers=ZIP, declared_length=len(self.archive) + 1
        )

        error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_http_202_and_206_are_refused_before_archive_bytes_are_copied(self):
        """Given a valid ZIP with 202 or 206, when fetched, then no bytes are copied or indexed."""
        original_builds = self.index.list_builds()
        for status in (202, 206):
            with self.subTest(status=status):
                sink = TrackingSink()
                self.mirror.replies[archive_path(RELEASE)] = Reply(
                    status=status, body=self.archive, headers=ZIP
                )
                with patch("nci_sip_mcp.release_archive.TemporaryFile", return_value=sink):
                    result = self.build()

                self.assertEqual(sink.writes, 0, f"HTTP {status} copied archive bytes")
                command_status, body, stderr = result
                self.assertEqual(command_status, 1, (body, stderr))
                error = body["error"]
                self.assertEqual(error["code"], "upstream_unavailable", error)
                self.assertEqual(error["details"]["status"], status, error)
                self.assertEqual(self.index.list_builds(), original_builds)

        self.mirror.replies[archive_path(RELEASE)] = Reply(body=self.archive, headers=ZIP)
        self.assertEqual(self.built()["manifest"]["version"], RELEASE)

    def test_a_denying_request_policy_prevents_any_archive_connection(self):
        """Given a denying policy, when requested, then no socket reaches the archive mirror."""
        policy = DenyArchiveRequest()
        with using_request_policy(policy):
            self.settings = Settings.from_env()
            self.context = Context(self.settings)
            self.assertIsNotNone(self.context.evs)
            with patch("nci_sip_mcp.cli.Context", return_value=self.context):
                status, body, stderr = self.build()

        self.assertEqual(self.mirror.connections, [])
        self.assertEqual(self.mirror.requests, [])
        self.assertEqual(
            policy.urls,
            [f"http://127.0.0.1:{self.mirror.server_port}{archive_path(RELEASE)}"],
        )
        self.assertEqual(status, 1, (body, stderr))
        self.assertEqual(body["error"]["code"], "upstream_unavailable", body)
        (only_build,) = self.index.list_builds()
        self.assertEqual(only_build.manifest.build_id, self.working)

    def test_a_lazy_archive_client_preserves_the_context_clients_captured_policy(self):
        """Given a captured denial, when fetched later, then the lazy archive client blocks I/O."""
        policy = DenyArchiveRequest()
        with using_request_policy(policy):
            self.settings = Settings.from_env()
            self.context = Context(self.settings)
            self.assertIsNotNone(self.context.evs)

        with patch("nci_sip_mcp.cli.Context", return_value=self.context):
            status, body, stderr = self.build()

        self.assertEqual(self.mirror.connections, [])
        self.assertEqual(self.mirror.requests, [])
        self.assertEqual(
            policy.urls,
            [f"http://127.0.0.1:{self.mirror.server_port}{archive_path(RELEASE)}"],
        )
        self.assertEqual(status, 1, (body, stderr))
        self.assertEqual(body["error"]["code"], "upstream_unavailable", body)
        (only_build,) = self.index.list_builds()
        self.assertEqual(only_build.manifest.build_id, self.working)

    def test_damaged_or_unsafe_archive_contents_are_refused_before_any_build(self):
        """Given invalid archive structure or order, then no candidate is stored."""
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
            ("member bound", self.archive, "MAX_MEMBER_BYTES", "bound_exceeded", "100"),
            ("archive bound", self.archive, "MAX_ARCHIVE_BYTES", "bound_exceeded", "100"),
            ("document type", zip_owl(doctype), None, "upstream_unavailable", "document type"),
            ("twice", zip_owl(duplicated(owl)), None, "upstream_unavailable", "C40704 appears"),
            ("axiom order", zip_owl(misordered(owl)), None, "upstream_unavailable", "follow"),
            (
                "axiom before class",
                zip_owl(axiom_before_class(owl)),
                None,
                "upstream_unavailable",
                "",
            ),
            ("late property", zip_owl(late_property(owl)), None, "upstream_unavailable", ""),
            ("unstated", zip_owl(unstated), None, "upstream_unavailable", "does not state"),
        )
        for name, archive, bound, code, reason in cases:
            bounded = patch(f"{bounds}.{bound}", 100) if bound else nullcontext()
            with self.subTest(name), bounded:
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=archive, headers=ZIP)
                error = self.refused()
                self.assertEqual(error["code"], code, error)
                if reason:
                    self.assertIn(reason, error["message"])
                if name == "member bound":
                    self.assertEqual(
                        error["details"],
                        {
                            "bound": "MAX_MEMBER_BYTES",
                            "limit": 100,
                            "reached": len(self.owl),
                        },
                    )

    def test_doctype_is_not_hidden_by_tag_like_comment_or_pi_prefixes(self):
        """Given `<fake` in a comment or PI, when DOCTYPE follows, then it is refused."""
        doctype = b'<!DOCTYPE rdf:RDF [<!ENTITY a "a">]>\n'
        for label, prefix in (
            ("comment", b"<!-- <fake -->\n"),
            ("processing instruction", b"<?before-root <fake?>\n"),
        ):
            with self.subTest(prefix=label):
                owl = self.owl.replace(b"<rdf:RDF", prefix + doctype + b"<rdf:RDF", 1)
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)
                self.assertIn("document type", error["message"])

    def test_a_root_beyond_the_xml_header_scan_limit_is_refused(self):
        """Given a long preamble, then a root beyond the scan limit is refused."""
        preamble = b"<!--" + b"x" * (2 * 1024 * 1024) + b"-->\n"
        owl = self.owl.replace(b"<rdf:RDF", preamble + b"<rdf:RDF", 1)
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

        error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_encrypted_and_unsupported_zip_members_are_structured_refusals(self):
        """Given undecodable ZIP methods, when imported, then each failure is structured."""
        for label, archive in (
            ("encrypted", encrypted(self.archive)),
            ("unsupported compression", unsupported_compression(self.archive)),
        ):
            with self.subTest(label=label):
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=archive, headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_only_stored_and_deflated_zip_members_are_accepted(self):
        """Given BZIP2 or LZMA, when imported, then refuse; a stored ZIP still builds."""
        for label, compression in (("BZIP2", ZIP_BZIP2), ("LZMA", ZIP_LZMA)):
            with self.subTest(compression=label):
                self.mirror.replies[archive_path(RELEASE)] = Reply(
                    body=zip_owl(self.owl, compression=compression), headers=ZIP
                )
                error = self.refused()
                self.assertEqual(error["code"], "upstream_unavailable", error)

        for label, compression in (("stored", ZIP_STORED), ("deflated", ZIP_DEFLATED)):
            with self.subTest(compression=label):
                self.mirror.replies[archive_path(RELEASE)] = Reply(
                    body=zip_owl(self.owl, compression=compression), headers=ZIP
                )
                status, body, stderr = self.build()
                self.assertEqual(status, 0, (body, stderr))
                self.assertEqual(body["manifest"]["version"], RELEASE)

    def test_unsupported_zip_version_and_directory_size_are_structured_refusals(self):
        """Given malformed ZIP metadata, when imported, then refusal is structured."""
        for label, archive in (
            ("unsupported version", unsupported_zip_version(self.archive)),
            ("invalid directory offset", invalid_directory_offset(self.archive)),
        ):
            with self.subTest(label=label):
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=archive, headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_zip_directory_einval_is_a_structured_refusal(self):
        """Given an invalid ZIP directory seek, when parsed, then refusal is structured."""
        with patch(
            "nci_sip_mcp.release_archive.zipfile.ZipFile",
            side_effect=OSError(EINVAL, "invalid archive directory offset"),
        ):
            error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_property_axioms_join_declared_properties_and_preserve_qualifier_values(self):
        """Given property axioms, when read, then they join entries with lossless qualifiers."""
        owl = self.owl
        first_class = (
            b'    <owl:Class rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"
            b'">'
        )
        declarations = b"""    <owl:AnnotationProperty rdf:about="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#P375">
        <NHC0>P375</NHC0><P108>External_Source</P108>
    </owl:AnnotationProperty>
    <owl:AnnotationProperty rdf:about="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#P211">
        <NHC0>P211</NHC0><P108>Registry_Reference</P108>
    </owl:AnnotationProperty>
"""
        owl = owl.replace(first_class, declarations + first_class, 1)
        preferred_name = b"<P108>Overall Emotional Well-Being Question</P108>"
        owl = owl.replace(
            preferred_name,
            preferred_name
            + b"\n        <P375>Source record</P375>"
            + b"\n        <P211>Registry record</P211>"
            + b"\n        <P999>Undeclared record</P999>",
            1,
        )
        axiom_anchor = b"    </owl:Class>\n    <owl:Axiom>"
        property_axioms = b"""    <owl:Axiom>
        <owl:annotatedSource rdf:resource="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"/>
        <owl:annotatedProperty rdf:resource="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#P375"/>
        <owl:annotatedTarget>Source record</owl:annotatedTarget>
        <P300>first</P300><P300>second</P300>
    </owl:Axiom>
    <owl:Axiom>
        <owl:annotatedSource rdf:resource="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"/>
        <owl:annotatedProperty rdf:resource="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#P211"/>
        <owl:annotatedTarget>Registry record</owl:annotatedTarget>
        <P301>single</P301>
    </owl:Axiom>
"""
        owl = owl.replace(
            axiom_anchor,
            b"    </owl:Class>\n" + property_axioms + b"    <owl:Axiom>",
            1,
        )
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

        self.succeeded("index-activate", self.built()["buildId"])
        properties = self.indexed("Overall Emotional Well-Being Question")["raw"]["properties"]
        selected = {
            entry["code"]: entry
            for entry in properties
            if entry["code"] in {"P375", "P211", "P999"}
        }
        self.assertEqual(
            selected,
            {
                "P375": {
                    "code": "P375",
                    "type": "External_Source",
                    "value": "Source record",
                    "qualifiers": {"P300": ["first", "second"]},
                },
                "P211": {
                    "code": "P211",
                    "type": "Registry_Reference",
                    "value": "Registry record",
                    "qualifiers": {"P301": "single"},
                },
                "P999": {"code": "P999", "value": "Undeclared record"},
            },
        )

    def test_property_axiom_for_unstated_value_refuses_the_archive(self):
        """Given an axiom for a property value the class lacks, then the archive is refused."""
        axiom = b"""    <owl:Axiom>
        <owl:annotatedSource rdf:resource="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C104597"/>
        <owl:annotatedProperty rdf:resource="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#P375"/>
        <owl:annotatedTarget>Not stated on the class</owl:annotatedTarget>
        <P300>source</P300>
    </owl:Axiom>
"""
        owl = self.owl.replace(
            b"    <owl:Axiom>\n        <owl:annotatedSource",
            axiom + b"    <owl:Axiom>\n        <owl:annotatedSource",
            1,
        )
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

        error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_impossible_archive_date_is_a_structured_refusal(self):
        """Given an impossible calendar date, when imported, then no build is created."""
        impossible_date = self.owl.replace(
            b"<dc:date>September 28, 2026</dc:date>",
            b"<dc:date>September 31, 2026</dc:date>",
            1,
        )
        self.mirror.replies[archive_path(RELEASE)] = Reply(
            body=zip_owl(impossible_date), headers=ZIP
        )

        error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)
        self.assertIn("date", error["message"].lower())

    def test_unknown_xml_encoding_is_a_structured_refusal(self):
        """Given unsupported XML encodings, when imported, then refusal is structured."""
        for encoding in ("no-such-xml-encoding", "gb2312", "utf-32"):
            with self.subTest(encoding=encoding):
                archive = self.owl.replace(
                    b'<?xml version="1.0"?>',
                    f'<?xml version="1.0" encoding="{encoding}"?>'.encode(),
                    1,
                )
                self.mirror.replies[archive_path(RELEASE)] = Reply(
                    body=zip_owl(archive), headers=ZIP
                )

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)
                self.assertIn("encoding", error["message"].lower())

    def test_archive_requires_one_ncit_ontology_and_one_version_declaration(self):
        """Given a non-NCIt or duplicate header, when built, then refuse the archive."""
        start = self.owl.index(b"    <owl:Ontology ")
        end = self.owl.index(b"    </owl:Ontology>", start) + len(b"    </owl:Ontology>")
        ontology = self.owl[start:end]
        cases = (
            (
                "non-NCIt ontology",
                self.owl.replace(
                    b'rdf:about="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl"',
                    b'rdf:about="https://example.org/other-ontology"',
                    1,
                ),
            ),
            (
                "duplicate NCIt ontology",
                self.owl.replace(ontology, ontology + b"\n" + ontology, 1),
            ),
            (
                "duplicate version declaration",
                self.owl.replace(
                    b"<owl:versionInfo>26.09d</owl:versionInfo>",
                    b"<owl:versionInfo>26.09d</owl:versionInfo>\n"
                    b"        <owl:versionInfo>26.09d</owl:versionInfo>",
                    1,
                ),
            ),
        )
        for label, owl in cases:
            with self.subTest(header=label):
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_archive_rejects_missing_header_and_duplicate_header_after_records(self):
        """Given no header or a later duplicate, when built, then refuse the archive."""
        start = self.owl.index(b"    <owl:Ontology ")
        end = self.owl.index(b"    </owl:Ontology>", start) + len(b"    </owl:Ontology>")
        ontology = self.owl[start:end]
        cases = (
            ("missing ontology header", self.owl[:start] + self.owl[end:]),
            (
                "duplicate ontology header after records",
                self.owl.replace(b"</rdf:RDF>", ontology + b"\n</rdf:RDF>", 1),
            ),
        )
        for case, owl in cases:
            with self.subTest(case=case):
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_malformed_version_is_withheld_and_not_echoed_in_the_cli_error(self):
        """Given malformed versionInfo, when imported, then it is withheld and not echoed."""
        canary = "private build of 26.09d;" + ("x" * 100_000)
        malformed_version = self.owl.replace(
            b"<owl:versionInfo>26.09d</owl:versionInfo>",
            f"<owl:versionInfo>{canary}</owl:versionInfo>".encode(),
            1,
        )
        self.mirror.replies[archive_path(RELEASE)] = Reply(
            body=zip_owl(malformed_version), headers=ZIP
        )

        error = self.refused()

        self.assertEqual(error["code"], "release_mismatch", error)
        self.assertEqual(
            error["details"],
            {"requested": RELEASE, "withheld": ["served"], "source": "evs"},
        )
        self.assertNotIn(canary, error["message"])
        self.assertLess(len(error["message"]), 512)

    def test_redacted_release_form_value_is_withheld_from_the_cli_error(self):
        """Given a secret-shaped release, when mismatched, then it is withheld."""
        declared = "26.10d"
        context = Context(Settings.from_env())
        context.evs.http.redact_values = (declared,)
        redacted_version = self.owl.replace(
            b"<owl:versionInfo>26.09d</owl:versionInfo>",
            f"<owl:versionInfo>{declared}</owl:versionInfo>".encode(),
            1,
        )
        requested = "26.12d"
        self.mirror.replies[archive_path(requested)] = Reply(
            body=zip_owl(redacted_version), headers=ZIP
        )

        with patch("nci_sip_mcp.cli.Context", return_value=context):
            status, body, stderr = self.build(release=requested)

        self.assertEqual(status, 1, (body, stderr))
        error = body["error"]
        self.assertEqual(
            error["details"],
            {"requested": requested, "withheld": ["served"], "source": "evs"},
        )
        self.assertNotIn(declared, error["message"])

    def test_archive_sink_enospc_is_an_actionable_cli_error_not_a_traceback(self):
        """Given ENOSPC at scratch creation, write or flush, then CLI returns recovery guidance."""
        failure = OSError(ENOSPC, "No space left on device")

        class FullSink(io.BytesIO):
            def __init__(self, failure_point: str) -> None:
                super().__init__()
                self.failure_point = failure_point
                self.close_calls = 0

            def write(self, chunk: bytes) -> int:
                if self.failure_point == "write":
                    super().write(chunk[: len(chunk) // 2])
                    raise failure
                return super().write(chunk)

            def flush(self) -> None:
                if self.failure_point == "flush":
                    raise failure
                super().flush()

            def close(self) -> None:
                self.close_calls += 1
                if self.close_calls == 1 and self.failure_point in {"write", "flush"}:
                    raise failure
                super().close()

        def close_sink(sink):
            sink.failure_point = "done"
            if not sink.closed:
                sink.close()

        for failure_point in ("create", "write", "flush"):
            with self.subTest(failure_point=failure_point):
                self.mirror.requests = []
                original_builds = self.index.list_builds()
                sink = None
                replacement = (
                    patch(
                        "nci_sip_mcp.release_archive.TemporaryFile",
                        side_effect=failure,
                    )
                    if failure_point == "create"
                    else patch("nci_sip_mcp.release_archive.TemporaryFile")
                )
                with replacement as temporary_file:
                    if failure_point != "create":
                        sink = FullSink(failure_point)
                        self.addCleanup(close_sink, sink)
                        temporary_file.return_value = sink
                    status, body, stderr = self.build()

                self.assertEqual(status, 1, (body, stderr))
                error = body["error"]
                self.assertEqual(error["code"], "internal_error", error)
                self.assertRegex(
                    error["message"].lower(),
                    r"(free|check).*(disk|space)|(disk|space).*(free|check)",
                )
                self.assertNotIn("Traceback", stderr)
                self.assertEqual(self.index.list_builds(), original_builds)
                self.assertEqual(bool(self.mirror.requests), failure_point != "create")
                if sink is not None:
                    self.assertEqual(sink.close_calls, 1)

    def test_archive_cannot_claim_to_be_a_different_release(self):
        """Given another release is declared, then mismatch has served/source details."""
        requested = "26.12d"
        self.mirror.replies[archive_path(requested)] = Reply(body=self.archive, headers=ZIP)
        status, body, stderr = self.build(release=requested)
        self.assertEqual(status, 1, (body, stderr))
        error = body["error"]
        self.assertEqual(error["code"], "release_mismatch", error)
        self.assertEqual(
            error["details"],
            {"requested": requested, "served": [RELEASE], "source": "evs"},
        )
        self.assertIn(RELEASE, error["message"])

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

    def test_fixture_mode_without_a_mirror_is_refused_without_network(self):
        """Given fixture mode without a mirror, then no live fallback is attempted."""
        environment = {
            "NCI_SIP_UPSTREAM_MODE": "fixture",
            "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
            "NCI_SIP_EVS_BASE_URL": "http://127.0.0.1:9/evs",
            "NCI_SIP_EVS_FHIR_BASE_URL": "http://127.0.0.1:9/fhir",
            "NCI_SIP_CADSR_BASE_URL": "http://127.0.0.1:9/cadsr",
            "NCI_SIP_CADSR_FTP_URL": "http://127.0.0.1:9/cadsr-ftp",
            "NCI_SIP_SSIS_SPARQL_URL": "http://127.0.0.1:9/ssis",
            "NCI_SIP_EVS_MAX_ATTEMPTS": "1",
            "no_proxy": "*",
        }
        attempts = []
        original_builds = self.index.list_builds()

        def block_network(address, *args, **kwargs):
            attempts.append(address)
            raise OSError("network disabled in this test")

        with (
            patch.dict(os.environ, environment, clear=True),
            patch("socket.create_connection", side_effect=block_network),
        ):
            status, body, stderr = self.build()

        self.assertEqual(status, 1, (body, stderr))
        self.assertEqual(
            (body["error"]["code"], body["error"]["details"]["parameter"]),
            ("invalid_request", MIRROR_SETTING),
        )
        self.assertEqual(attempts, [])
        self.assertEqual(self.mirror.connections, [])
        self.assertEqual(self.index.list_builds(), original_builds)

    def test_live_mode_without_a_mirror_uses_the_live_archive_default(self):
        """Given live mode without a mirror, then the live archive URL is used."""
        environment = {
            "NCI_SIP_UPSTREAM_MODE": "live",
            "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
            "NCI_SIP_EVS_MAX_ATTEMPTS": "1",
            "no_proxy": "*",
        }
        attempts = []
        original_builds = self.index.list_builds()

        def block_network(address, *args, **kwargs):
            attempts.append(address)
            raise OSError("network disabled in this test")

        with (
            patch.dict(os.environ, environment, clear=True),
            patch("socket.create_connection", side_effect=block_network),
        ):
            status, body, stderr = self.build()

        self.assertEqual(status, 1, (body, stderr))
        self.assertEqual(body["error"]["code"], "upstream_unavailable", body)
        self.assertEqual(len(attempts), 1)
        host, port = attempts[0]
        self.assertEqual(host, urlsplit(DEFAULT_EVS_FTP_URL).hostname)
        self.assertEqual(port, 443)
        self.assertEqual(self.mirror.connections, [])
        self.assertEqual(self.index.list_builds(), original_builds)

    def test_missing_or_malformed_release_and_malformed_digest_are_refused_before_download(self):
        """Given invalid release or digest pins, then validation fails before mirror I/O."""
        original_builds = self.index.list_builds()
        for arguments, parameter in (
            (("index-build",), "release"),
            (("index-build", "--release", "invalid"), "release"),
            (("index-build", "--release", RELEASE, "--sha256", "not-a-digest"), "sha256"),
            (("index-build", "--release", RELEASE, "--sha256", "a" * 63), "sha256"),
            (("index-build", "--release", RELEASE, "--sha256", "A" * 64), "sha256"),
        ):
            with self.subTest(arguments=arguments):
                status, body, stderr = self.cli(*arguments)
                self.assertEqual(status, 1, (body, stderr))
                self.assertEqual(self.mirror.requests, [])
                self.assertEqual(self.index.list_builds(), original_builds)
                self.assertEqual(body["error"]["code"], "invalid_request", body)
                self.assertEqual(body["error"]["details"]["parameter"], parameter)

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

    def test_archive_stage_precedence_and_deprecated_status_reach_cli_and_mcp(self):
        """Given archived owl:deprecated and P310 status metadata,
        when CLI search and MCP search_concepts serialize indexed concepts, then retirement
        precedence, Deprecated_Concept, active fallbacks, and original status fields survive.
        Regression: ignoring owl:deprecated or overwriting active/status(es) changes archive
        results. Coverage gap: neither public result boundary asserted archive-derived stage.
        Interface: CLI search hits and MCP search_concepts hits over an activated archive.
        """
        deprecated = (
            b'<owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">'
            b"true</owl:deprecated>"
        )
        marked_class = b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C27267"
        retired_status = b"        <P310>Retired_Concept</P310>\n"
        marked_start = self.owl.index(marked_class)
        marked_end = self.owl.index(b"</owl:Class>", marked_start)
        marked_record = self.owl[marked_start:marked_end]
        self.assertEqual(marked_record.count(retired_status), 1)
        marker_over_obsolete = (
            self.owl[:marked_start]
            + marked_record.replace(retired_status, b"", 1)
            + self.owl[marked_end:]
        )
        treatment = (
            b"        <P310>Retired_Concept</P310>\n"
            b"        <rdfs:label>Treatment</rdfs:label>\n        " + deprecated + b"\n"
        )
        deprecated_status = b"        <P108>Telangiectasia</P108>"
        unknown_status = b"        <P108>Receptor Tyrosine Kinase Inhibition</P108>"
        self.assertEqual(marker_over_obsolete.count(treatment), 1)
        self.assertEqual(self.owl.count(deprecated_status), 1)
        self.assertEqual(self.owl.count(unknown_status), 1)
        owl = (
            marker_over_obsolete.replace(
                treatment, treatment.replace(b"        " + deprecated, b""), 1
            )
            .replace(
                deprecated_status,
                deprecated_status + b"\n        <P310>Deprecated_Concept</P310>",
            )
            .replace(
                unknown_status,
                unknown_status + b"\n        <P310>Local_Review</P310>",
            )
        )
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)
        self.succeeded("index-activate", self.built()["buildId"])

        for name, stage in (
            ("Leukemia (Antiquated)", "obsolete"),
            ("Lymphoma/Leukemia by Kiel Classification (Antiquated)", "retired"),
            ("Telangiectasia", "deprecated"),
            ("Treatment", "retired"),
            ("Retired Concept 2003", "retired"),
            ("Overall Emotional Well-Being Question", "active"),
            ("Receptor Tyrosine Kinase Inhibition", "active"),
        ):
            with self.subTest(name=name):
                row = self.indexed(name)
                self.assertEqual(row.get("stage"), stage)
        leukemic = self.indexed("Leukemia (Antiquated)")
        self.assertIs(leukemic["active"], True)
        self.assertEqual(leukemic["statuses"], ["Header_Concept", "Obsolete_Concept"])
        self.assertEqual(leukemic["raw"]["statuses"], ["Header_Concept", "Obsolete_Concept"])
        marked = self.indexed("Lymphoma/Leukemia by Kiel Classification (Antiquated)")
        self.assertEqual(marked["statuses"], ["Header_Concept", "Obsolete_Concept"])
        self.assertIs(marked["raw"]["deprecated"], True)
        self.assertEqual(self.indexed("Treatment")["status"], "Retired_Concept")
        telangiectasia = self.indexed("Telangiectasia")
        self.assertEqual(telangiectasia["status"], "Deprecated_Concept")

        self.settings = Settings.from_env()
        self.context = Context(self.settings)
        response = self.session(
            lambda client: client.call_tool(
                "search_concepts",
                {
                    "terminology": "ncit",
                    "release": RELEASE,
                    "query": "Telangiectasia",
                    "mode": "semantic",
                    "limit": 10,
                },
            )
        )
        self.assertFalse(response.is_error, response.structured_content)
        hits = response.structured_content["results"]
        matches = [row["concept"] for row in hits if row["concept"]["code"] == "C28194"]
        self.assertEqual(len(matches), 1, hits)
        self.assertEqual(matches[0].get("stage"), "deprecated")

    def test_class_with_multiple_deprecated_elements_is_refused_in_either_order(self):
        """Given multiple deprecated elements, when built, then refuse regardless of their order."""
        class_start = self.owl.index(
            b'    <owl:Class rdf:about="http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C83479">'
        )
        class_end = self.owl.index(b"</owl:Class>", class_start)
        class_record = self.owl[class_start:class_end]
        deprecated = (
            b'<owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">'
            b"true</owl:deprecated>"
        )
        self.assertEqual(class_record.count(deprecated), 1)
        variants = (
            (
                "true then false",
                deprecated + b'\n        <owl:deprecated rdf:datatype="'
                b'http://www.w3.org/2001/XMLSchema#boolean">false</owl:deprecated>',
            ),
            (
                "false then true",
                b'<owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">'
                b"false</owl:deprecated>\n        " + deprecated,
            ),
        )
        for order, elements in variants:
            with self.subTest(order=order):
                owl = (
                    self.owl[:class_start]
                    + class_record.replace(deprecated, elements, 1)
                    + self.owl[class_end:]
                )
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_classless_term_group_description_does_not_block_archive_build(self):
        """Given a classless term-group description, when built, then keep valid class data."""
        term_group = (
            b'    <rdf:Description rdf:about="'
            b"http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#P383"
            b'">\n        <P108>term-group</P108>\n        <P383>SY</P383>\n'
            b"    </rdf:Description>\n"
        )
        owl = self.owl.replace(b"    <owl:Class", term_group + b"    <owl:Class", 1)
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

        build = self.built()

        self.assertEqual(build["manifest"]["concepts"], 7)
        self.succeeded("index-activate", build["buildId"])
        self.assertEqual(self.indexed("Receptor Tyrosine Kinase Inhibition")["code"], "C40704")

    def test_xsd_boolean_deprecation_forms_are_preserved_for_active_concepts(self):
        """Given xsd:boolean lexical forms, when built, then preserve values and counts."""
        original = (
            b"<rdfs:label>Retired Concept 2003</rdfs:label>\n"
            b'        <owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">'
            b"true</owl:deprecated>"
        )
        self.assertEqual(self.owl.count(original), 1)
        cases = (
            ("one", b"1", True, 1),
            ("false", b"false", False, 0),
            ("zero", b"0", False, 0),
        )
        for label, lexical, expected, count in cases:
            with self.subTest(lexical=label):
                replacement = original.replace(
                    b">true</owl:deprecated>", b">" + lexical + b"</owl:deprecated>", 1
                )
                owl = self.owl.replace(original, replacement, 1)
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                build = self.built()

                self.assertEqual(build.get("deprecatedWithoutRetiredStatus"), count)
                self.succeeded("index-activate", build["buildId"])
                concept = self.indexed("Retired Concept 2003")
                self.assertIs(concept["active"], True)
                self.assertIn("deprecated", concept["raw"])
                self.assertIs(concept["raw"]["deprecated"], expected)
                self.assertNotIn("statuses", concept["raw"])

    def test_invalid_xsd_boolean_deprecation_refuses_the_archive(self):
        """Given an invalid xsd:boolean, when built, then refuse without creating a build."""
        original = (
            b"<rdfs:label>Retired Concept 2003</rdfs:label>\n"
            b'        <owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">'
            b"true</owl:deprecated>"
        )
        self.assertEqual(self.owl.count(original), 1)
        invalid = original.replace(b">true</owl:deprecated>", b">yes</owl:deprecated>", 1)
        owl = self.owl.replace(original, invalid, 1)
        self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

        error = self.refused()

        self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_true_deprecation_without_xsd_boolean_refuses_the_archive(self):
        """Given owl:deprecated true without xsd:boolean, when built, then refuse the archive."""
        original = (
            b"<rdfs:label>Retired Concept 2003</rdfs:label>\n"
            b'        <owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">'
            b"true</owl:deprecated>"
        )
        self.assertEqual(self.owl.count(original), 1)
        datatypes = (
            ("absent", b"<owl:deprecated>"),
            (
                "xsd:string",
                b'<owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#string">',
            ),
        )
        for datatype, opening in datatypes:
            with self.subTest(datatype=datatype):
                replacement = original.replace(
                    b'<owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">',
                    opening,
                    1,
                )
                owl = self.owl.replace(original, replacement, 1)
                self.mirror.replies[archive_path(RELEASE)] = Reply(body=zip_owl(owl), headers=ZIP)

                error = self.refused()

                self.assertEqual(error["code"], "upstream_unavailable", error)

    def test_mcp_retired_search_includes_a_concept_with_retirement_not_first(self):
        self.succeeded("index-activate", self.built()["buildId"])
        archived = self.indexed("Treatment")
        self.assertEqual(archived["code"], "C15368")
        self.assertIs(archived["active"], False)
        self.assertEqual(archived["raw"]["statuses"], ["Retired_Concept"])
        statuses = ["Header_Concept", "Obsolete_Concept", "Retired_Concept"]
        metadata = terminology_row(RELEASE, DATE) | {
            "metadata": {"retiredStatusValue": "Retired_Concept", "conceptStatuses": statuses}
        }
        self.mirror.replies[REST_TERMINOLOGIES] = Reply(
            body=json.dumps([metadata]).encode(), headers={"Content-Type": "application/json"}
        )
        self.settings = Settings.from_env()
        self.context = Context(self.settings)
        for mode in ("semantic", "hybrid"):
            with self.subTest(mode=mode):
                response = self.session(
                    lambda client, search_mode=mode: client.call_tool(
                        "search_concepts",
                        {
                            "terminology": "ncit",
                            "release": RELEASE,
                            "query": "Leukemia",
                            "mode": search_mode,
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
                for hit in hits:
                    concept = hit["concept"]
                    self.assertIn(
                        "Retired_Concept",
                        [concept.get("status"), *concept.get("statuses", [])],
                        hit,
                    )

    def test_mcp_retired_search_warns_on_an_active_archive_concept_marked_retired(self):
        self.succeeded("index-activate", self.built()["buildId"])
        with closing(sqlite3.connect(self.index.store.path)) as connection, connection:
            changed = connection.execute(
                "UPDATE records SET payload = json_set(payload, ?, json(?)) WHERE key = ?",
                ("$.raw.active", "true", "C15368"),
            )
            self.assertEqual(changed.rowcount, 1)
        stored = self.indexed("Treatment")
        self.assertEqual(stored["code"], "C15368")
        self.assertIs(stored["active"], True)
        self.assertEqual(stored["raw"]["statuses"], ["Retired_Concept"])

        metadata = terminology_row(RELEASE, DATE) | {
            "metadata": {
                "retiredStatusValue": "Retired_Concept",
                "conceptStatuses": ["Retired_Concept"],
            }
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
                    "query": "Treatment",
                    "mode": "semantic",
                    "retired": "only",
                    "limit": 10,
                },
            )
        )
        self.assertFalse(response.is_error, response.structured_content)
        result = response.structured_content
        self.assertEqual(result["totalKnown"], 2)
        hits = {hit["concept"]["code"]: hit["concept"] for hit in result["results"]}
        self.assertEqual(set(hits), {"C15368", "C27267"})
        concept = hits["C15368"]
        self.assertIs(concept["active"], True)
        self.assertIn("Retired_Concept", [concept.get("status"), *concept.get("statuses", [])])
        self.assertEqual(
            concept["warning"], "Stored retirement status conflicts with the retired-only filter."
        )

    def test_successful_file_build_does_not_contact_evs_rest(self):
        status, body, stderr = self.build()
        self.assertEqual([path for path in self.mirror.requests if path.startswith("/rest/")], [])
        self.assertEqual(status, 0, (body, stderr))
        self.assertEqual(body["manifest"]["version"], RELEASE)
