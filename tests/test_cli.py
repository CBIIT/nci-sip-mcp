import errno
import io
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from index_cases import activate_sample, build_ids, inactive_build, open_test_index

import nci_sip_mcp
from fakes import (
    FakeEVS,
    Reply,
    ServerTestCase,
    captured,
    concept,
    records,
    release,
    terminology_row,
)
from nci_sip_mcp import cli
from nci_sip_mcp.cli import build_parser, main
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context, HashingEmbeddingProvider
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.index_adapter import STORE_NAME
from nci_sip_mcp.registry import SPECS
from test_server import ServerFixture
from test_traversal import complete_graph

NEOPLASM = concept(
    "C3262",
    "Neoplasm",
    synonyms=[{"name": "Tumor"}],
    parents=[{"code": "C2991", "name": "Disease or Disorder"}],
    children=[{"code": "C4741", "name": "Neoplasm by Morphology"}],
    roles=[{"type": "Disease_Has_Abnormal_Cell", "relatedCode": "C12922", "relatedName": "Cell"}],
    associations=[
        {"type": "Concept_In_Subset", "relatedCode": "C165258", "relatedName": "A Subset"}
    ],
)
KINASE = concept("C40704", "Receptor Tyrosine Kinase Inhibition")
NCIT_INDEX_RECOVERY = "Select a compatible NCIt snapshot or supply the correct NCIt data directory."
# Reserve part of AnyIO's 40 workers for /ready and other server work.
SERVER_WORKER_RESERVE = 8


class ParserTest(unittest.TestCase):
    def test_traverse_options(self):
        args = build_parser().parse_args(
            [
                "traverse",
                "C3262",
                "--max-edges",
                "25",
                "--edge-type",
                "role",
                "--edge-type",
                "child",
            ]
        )

        self.assertEqual(args.max_edges, 25)
        self.assertEqual(args.edge_types, ["role", "child"])
        self.assertEqual((args.direction, args.max_depth, args.max_nodes), ("out", 2, 200))
        self.assertEqual(build_parser().parse_args(["traverse", "C3262"]).max_edges, 1000)

    def test_search_defaults(self):
        args = build_parser().parse_args(["search", "tumor"])

        self.assertEqual((args.limit, args.mode), (10, "hybrid"))

    def test_unknown_choices_are_rejected_by_the_parser(self):
        for argv in (
            ["traverse", "C3262", "--edge-type", "sibling"],
            ["traverse", "C3262", "--direction", "sideways"],
            ["search", "tumor", "--mode", "fuzzy"],
        ):
            with (
                self.subTest(argv=argv),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                build_parser().parse_args(argv)


class StorageOperatorCLITest(unittest.TestCase):
    def storage_case(self, root, confidential):
        tail = "license-secret-4711/password-secret-6722" if confidential else "operator-index"
        path = Path(root) / tail
        path.mkdir(parents=True)
        database = path / STORE_NAME
        database.write_bytes(b"not a database" * 100)
        environment = {
            key: value for key, value in os.environ.items() if not key.startswith("NCI_SIP_")
        }
        environment.update(NCI_SIP_DATA_DIR=str(path), NCI_SIP_LOG_LEVEL="ERROR")
        hidden = ("license-secret-4711", "password-secret-6722") if confidential else ()
        if confidential:
            environment.update(
                NCI_SIP_EVS_LICENSE_KEY=hidden[0],
                NCI_SIP_CADSR_CREDENTIAL="operator:" + hidden[1],
            )
        return environment, database, hidden

    def diagnostic_rows(self, text, event):
        rows = [json.loads(line) for line in text.splitlines()]
        return [row for row in rows if row["event"] == event]

    def test_cli_storage_error_identifies_the_private_file_on_stderr(self):
        with tempfile.TemporaryDirectory() as root:
            for confidential in (False, True):
                with self.subTest(confidential=confidential):
                    environment, database, hidden = self.storage_case(root, confidential)
                    ran = subprocess.run(
                        [sys.executable, "-m", "nci_sip_mcp.cli", "index-builds"],
                        env=environment,
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=30,
                    )
                    self.assertEqual(ran.returncode, 1, ran.stderr)
                    error = json.loads(ran.stdout)["error"]
                    self.assertEqual(error["code"], "internal_error")
                    for forbidden in (str(database), "not a database", *hidden):
                        self.assertNotIn(forbidden, ran.stdout)
                    diagnostics = self.diagnostic_rows(ran.stderr, "index_storage_failed")
                    self.assertEqual(len(diagnostics), 1, ran.stderr)
                    diagnostic = diagnostics[0]
                    expected_file = str(database)
                    for secret in hidden:
                        expected_file = expected_file.replace(secret, "[redacted]")
                        self.assertNotIn(secret, ran.stderr)
                    self.assertEqual(diagnostic["indexFile"], expected_file)
                    self.assertEqual(diagnostic["errorType"], "IndexStorageError")
                    self.assertEqual(diagnostic["correlationId"], error["correlationId"])
                    self.assertEqual(diagnostic["level"], "ERROR")
                    self.assertNotIn("not a database", ran.stderr)
                    completions = self.diagnostic_rows(ran.stderr, "call_completed")
                    self.assertEqual(len(completions), 1, ran.stderr)
                    self.assertEqual(completions[0]["status"], "error")
                    self.assertEqual(completions[0]["responseCode"], "internal_error")

    def test_an_index_only_an_earlier_version_can_serve_is_a_warning_at_startup(self):
        with tempfile.TemporaryDirectory() as root:
            environment, database, _ = self.storage_case(root, confidential=False)
            environment["NCI_SIP_LOG_LEVEL"] = "WARNING"
            database.unlink()

            def warnings():
                ran = subprocess.run(
                    [sys.executable, "-m", "nci_sip_mcp.cli", "index-builds"],
                    env=environment,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=30,
                )
                return self.diagnostic_rows(ran.stderr, "index_from_earlier_version")

            self.assertEqual(warnings(), [])
            (database.parent / "nci_si.sqlite3").write_bytes(b"schema 6")
            (warning,) = warnings()
            self.assertEqual(warning["level"], "WARNING")
            self.assertEqual(warning["earlierIndex"], "nci_si.sqlite3")
            self.assertEqual(warning["expectedIndex"], STORE_NAME)
            self.assertNotIn(root, json.dumps(warning))

            index = open_test_index(database.parent)
            inactive_build(index, [NEOPLASM])
            self.assertEqual(len(warnings()), 1)
            activate_sample(index, [NEOPLASM])
            self.assertEqual(warnings(), [])


@patch("nci_sip_mcp.cli.configure_logging")
class MainTest(unittest.TestCase):
    def test_cli_invocations_do_not_reuse_an_implicit_release(self, _):
        context = self.fake_context()
        first_code, first, _ = self.run_cli("lookup", "C3262", "--live-only", context=context)
        context.evs.release = release("26.07d")
        context.evs.concepts["C3262"] = dict(context.evs.concepts["C3262"], version="26.07d")
        second_code, second, _ = self.run_cli("lookup", "C3262", "--live-only", context=context)
        self.assertEqual((first_code, second_code), (0, 0))
        self.assertEqual(first["provenance"]["release"]["identifier"], "26.06e")
        self.assertEqual(second["provenance"]["release"]["identifier"], "26.07d")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)

    def fake_context(self):
        return Context(
            Settings(data_dir=self.path),
            evs=complete_graph(FakeEVS([NEOPLASM, KINASE])),
            embedding_provider=HashingEmbeddingProvider(),
        )

    def run_cli(self, *argv, context="fake", **environment):
        """Run `main` and return (exit code, parsed stdout, stderr text).

        `context` is "fake" for a real context over FakeEVS, "real" to let the
        CLI build its own, or an object to hand to the CLI as the context.
        """

        stdout, stderr = io.StringIO(), io.StringIO()
        environment.setdefault("NCI_SIP_DATA_DIR", str(self.path))
        patches = [
            patch.object(sys, "argv", ["nci-sip-mcp", *argv]),
            patch.dict(os.environ, environment, clear=True),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ]
        if context == "fake":
            context = self.fake_context()
        if context != "real":
            patches.append(patch("nci_sip_mcp.cli.Context", return_value=context))
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            code = main()
        return code, json.loads(stdout.getvalue() or "null"), stderr.getvalue()

    def test_more_entries_than_one_list_may_have_are_refused_before_upstream_work(self, _):
        include = ["--include", "valueDomain"] * 1001
        with patch("nci_sip_mcp.http_client.HttpClient.get_json") as sent:
            code, body, _ = self.run_cli("get-data-element", "--public-id", "1", *include)
        self.assertEqual(code, 1)
        self.assertEqual(body["error"]["code"], "invalid_request")
        self.assertEqual(body["error"]["details"]["parameter"], "include")
        self.assertIn("1,000 entries", body["error"]["message"])
        sent.assert_not_called()

    def test_ncit_operators_refuse_foreign_candidates_without_an_active_build(self, _):
        foreign = [NEOPLASM | {"terminology": "other"}]
        for operation, option in (
            ("index-rebuild", ()),
            ("index-activate", ()),
            ("evaluate", ("--build-id",)),
        ):
            with self.subTest(operation=operation):
                path = self.path / operation
                index = open_test_index(path)
                candidate, standby = (inactive_build(index, foreign) for _ in range(2))

                self.assert_ncit_operator_refusal(path, operation, *option, candidate.build_id)

                self.assertIsNone(index.get_active_manifest())
                code, result, _ = self.run_cli(
                    "index-builds", context="real", NCI_SIP_DATA_DIR=str(path)
                )
                self.assertEqual(code, 0)
                self.assertCountEqual(
                    [(item["build_id"], item["terminology"]) for item in result["builds"]],
                    [(candidate.build_id, "other"), (standby.build_id, "other")],
                )

    def test_ncit_rollback_refuses_a_foreign_predecessor_without_pruning(self, _):
        index = open_test_index(self.path)
        foreign = [NEOPLASM | {"terminology": "other"}]
        previous, active = (activate_sample(index, foreign) for _ in range(2))
        standby = inactive_build(index, foreign)

        self.assert_ncit_operator_refusal(self.path, "index-activate", previous.build_id)

        self.assertEqual(index.get_active_manifest(), active)
        self.assertEqual(build_ids(index), {previous.build_id, active.build_id, standby.build_id})

    def test_ncit_evaluate_refuses_a_foreign_active_build_by_default_and_explicitly(self, _):
        index = open_test_index(self.path)
        active = activate_sample(index, [NEOPLASM | {"terminology": "other"}])
        for selection in ((), ("--build-id", active.build_id)):
            with self.subTest(selection=selection):
                self.assert_ncit_operator_refusal(self.path, "evaluate", *selection)
                (build,) = index.list_builds()
                self.assertEqual(build.reports, {})

    def assert_ncit_operator_refusal(self, path, *argv):
        code, result, _ = self.run_cli(*argv, context="real", NCI_SIP_DATA_DIR=str(path))
        self.assertEqual(code, 1, result)
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertTrue(result["error"]["message"].endswith(NCIT_INDEX_RECOVERY))

    def test_index_download_out_of_space_names_temporary_storage_without_a_traceback(self, _):
        full = OSError(errno.ENOSPC, "private filesystem message", "/private/download-path")
        with patch("terminology_semantic_index.ingest.TemporaryFile", side_effect=full):
            code, result, stderr = self.run_cli("index-build")

        self.assertEqual(code, 1)
        error = result["error"]
        self.assertEqual(error["code"], "internal_error")
        self.assertIn("Index storage is unavailable", error["message"])
        self.assertIn("Free space in the temporary directory", error["message"])
        self.assertNotIn("private", json.dumps(result) + stderr)
        self.assertNotIn("Traceback", stderr)

    def test_each_command_prints_its_result_and_exits_zero(self, _):
        code, manifest, _ = self.run_cli("index-sample", "C3262")
        self.assertEqual((code, manifest["concepts"]), (0, 1))

        code, lookup, _ = self.run_cli("lookup", "C3262", "--include-raw")
        self.assertEqual((code, lookup["provenance"]["source"]), (0, "evs_rest"))
        self.assertIn("raw", lookup)

        code, search, _ = self.run_cli("search", "tumor", "--mode", "bm25", "--limit", "1")
        self.assertEqual((code, search["hits"][0]["concept"]["code"]), (0, "C3262"))

        code, traversal, _ = self.run_cli("traverse", "C3262", "--max-depth", "1", "--no-roles")
        self.assertEqual((code, traversal["edges"][0]["target_code"]), (0, "C4741"))

        code, info, _ = self.run_cli("release-info")
        self.assertEqual((code, info["active_index"]["version"]), (0, "26.06e"))
        self.assertEqual(
            info["selected_release"],
            {
                "terminology": "ncit",
                "channel": "monthly",
                "version": "26.06e",
                "date": "2026-06-29",
            },
        )

        code, evaluation, _ = self.run_cli("evaluate")
        self.assertEqual((code, len(evaluation["results"])), (0, 3))

    def test_a_concept_without_a_usable_code_or_name_is_refused(self, _):
        for command, field in (
            ("lookup", "code"),
            ("lookup", "name"),
            ("index-sample", "name"),
        ):
            for value in (None, "", 7):
                with self.subTest(command=command, field=field, value=value):
                    context = self.fake_context()
                    context.evs.concepts["C3262"] = NEOPLASM | {field: value}
                    code, result, _ = self.run_cli(command, "C3262", context=context)
                    self.assertEqual(code, 1, result)
                    self.assertEqual(result["error"]["code"], "upstream_unavailable")

    def test_lookup_keeps_omitted_evidence_fields_absent_and_sent_ones_unchanged(self, _):
        context = self.fake_context()
        context.evs.concepts["C3262"] = NEOPLASM | {
            "definitions": [{"definition": "A growth."}, {"definition": "B", "source": None}],
            "synonyms": [{"name": "Tumor"}, {"name": "T", "termType": "SY", "source": "NCI"}],
        }
        code, result, _ = self.run_cli("lookup", "C3262", context=context)
        self.assertEqual(code, 0, result)
        self.assertEqual(
            result["evidence"]["definitions"],
            [{"definition": "A growth."}, {"definition": "B", "source": None}],
        )
        self.assertEqual(
            result["evidence"]["synonyms"],
            [{"name": "Tumor"}, {"name": "T", "term_type": "SY", "source": "NCI"}],
        )

    def test_search_and_lookup_print_the_raw_payload_only_with_the_flag(self, _):
        self.run_cli("index-sample", "C3262")

        for argv in (("lookup", "C3262"), ("search", "neoplasm")):
            with self.subTest(argv=argv):
                _, plain, _ = self.run_cli(*argv)
                _, raw, _ = self.run_cli(*argv, "--include-raw")

                self.assertNotIn("raw", json.dumps(plain))
                self.assertIn('"raw"', json.dumps(raw))

    def test_index_search_and_lookup_options_shape_the_result(self, _):
        code, manifest, _ = self.run_cli("index-sample", "C3262", "C40704")
        self.assertEqual((code, manifest["concepts"]), (0, 2))

        options = ("--limit", "1", "--mode", "vector", "--include-raw")
        _, search, _ = self.run_cli("search", "kinase tumor", *options)
        self.assertEqual((search["mode"], len(search["hits"])), ("vector", 1))
        self.assertIn("raw", search["hits"][0]["concept"])

        # With EVS down, a lookup falls back to the index unless --live-only forbids it.
        context = self.fake_context()
        context.evs.errors = {"get_concept": UpstreamUnavailableError("down")}
        code, cached, _ = self.run_cli("lookup", "C3262", "--include-raw", context=context)
        self.assertEqual((code, cached["provenance"]["servedBy"]), (0, "index"))
        self.assertIn("raw", cached)
        code, failed, _ = self.run_cli("lookup", "C3262", "--live-only", context=context)
        self.assertEqual((code, failed["error"]["code"]), (1, "upstream_unavailable"))

    def test_one_sample_keeps_the_retrieval_time_of_each_evs_batch(self, _):
        context = self.fake_context()
        context.settings = replace(context.settings, index_batch_size=1)
        arrivals = {"C3262": "2026-06-29T13:14:15Z", "C40704": "2026-06-29T13:15:16Z"}
        read = context.evs.get_concepts_by_codes
        now = "2026-06-29T13:14:00Z"

        def receive(codes, **options):
            nonlocal now
            rows = read(codes, **options)
            now = arrivals[codes[0]]
            return rows

        with (
            patch.object(context.evs, "get_concepts_by_codes", receive),
            patch("nci_sip_mcp.evs.utc_now_iso", side_effect=lambda: now),
        ):
            code, result, _ = self.run_cli("index-sample", *arrivals, context=context)
        self.assertEqual(code, 0, result)
        context.evs.errors = {"get_concept": UpstreamUnavailableError("down")}
        for identifier, timestamp in arrivals.items():
            code, stored, _ = self.run_cli("lookup", identifier, context=context)
            self.assertEqual(code, 0, stored)
            self.assertEqual(stored["provenance"]["retrievedAt"], timestamp)

    def test_default_search_and_fallback_lookup_show_the_published_retirement(self, _):
        retired = concept("C15368", "Treatment", active=False, conceptStatus="Retired_Concept")
        current = NEOPLASM | {"active": True}

        def context(**errors):
            evs = FakeEVS([current, retired])
            evs.errors = errors
            return Context(
                Settings(data_dir=self.path), evs=evs, embedding_provider=HashingEmbeddingProvider()
            )

        code, manifest, _ = self.run_cli("index-sample", "C15368", "C3262", context=context())
        self.assertEqual((code, manifest["concepts"]), (0, 2))
        _, search, _ = self.run_cli("search", "Treatment", "--limit", "1", context=context())
        offline = context(get_concept=UpstreamUnavailableError("down"))
        _, cached, _ = self.run_cli("lookup", "C15368", context=offline)
        _, active, _ = self.run_cli("lookup", "C3262", context=offline)

        best = search["hits"][0]["concept"]
        shown = [(item["code"], item.get("active"), item.get("status")) for item in (best, cached)]
        self.assertEqual(shown, [("C15368", False, "Retired_Concept")] * 2)
        # Only the values EVS sent: no status where it sent none.
        self.assertEqual((active["active"], "status" in active), (True, False))

    def test_a_credential_goes_only_to_https_or_this_machine(self, _):
        commands = {
            "evs": (
                ("lookup", "C3262", "--live-only"),
                "NCI_SIP_EVS_LICENSE_KEY",
                "evs-route-test-key",
            ),
            "cadsr": (
                ("get-data-element", "--public-id", "2200604"),
                "NCI_SIP_CADSR_CREDENTIAL",
                "operator:cadsr-route-test",
            ),
        }
        # Plain http carries a credential only to a loopback host, as local fakes do.
        routes = {
            "http://{api}.example.test": False,
            "https://{api}.example.test": True,
            "http://127.0.0.1:8080": True,
            "http://[::1]:8080": True,
            "http://localhost:8080": True,
        }
        for (api, (argv, variable, secret)), (route, sends) in product(
            commands.items(), routes.items()
        ):
            base, url = f"NCI_SIP_{api.upper()}_BASE_URL", route.format(api=api)
            sent = []

            def offline(request, timeout, sent=sent):
                sent.append((request.full_url, dict(request.header_items())))
                raise URLError("offline")

            with (
                self.subTest(api=api, route=url),
                patch("nci_sip_mcp.http_client._open", side_effect=offline),
            ):
                code, result, _ = self.run_cli(
                    *argv, context="real", **{base: url, variable: secret}
                )
                self.assertEqual(code, 1, result)
                if sends:
                    self.assertTrue(sent and sent[0][0].startswith(url), sent)
                    headers = sent[0][1]
                    self.assertIn(
                        secret if api == "evs" else "Authorization",
                        [
                            *headers.values(),
                            *headers,
                        ],
                    )
                    continue
                self.assertEqual(sent, [])
                self.assertEqual(
                    (result["error"]["code"], result["error"]["details"]["parameter"]),
                    ("invalid_request", base),
                )

    def test_an_evs_key_requires_https_for_remote_fhir_even_when_rest_uses_https(self, _):
        with patch("nci_sip_mcp.http_client._open", side_effect=URLError("offline")) as opened:
            code, result, _ = self.run_cli(
                "list-terminologies",
                context="real",
                NCI_SIP_EVS_LICENSE_KEY="evs-route-test-key",
                NCI_SIP_EVS_BASE_URL="https://evs.example.test",
                NCI_SIP_EVS_FHIR_BASE_URL="http://fhir.example.test",
            )

        opened.assert_not_called()
        self.assertEqual(code, 1, result)
        self.assertEqual(
            (result["error"]["code"], result["error"]["details"]["parameter"]),
            ("invalid_request", "NCI_SIP_EVS_FHIR_BASE_URL"),
        )

    def test_one_command_reports_one_correlation_identifier(self, _):
        context = self.fake_context()
        context.evs.errors = {
            "get_api_version": UpstreamUnavailableError("down"),
            "get_terminologies": UpstreamUnavailableError("down"),
        }

        code, info, _ = self.run_cli("release-info", context=context)

        nested = [info["evs_api"]["error"], info["selected_release"]["error"]]
        self.assertEqual(code, 0)
        self.assertEqual(len({error["correlationId"] for error in nested}), 1)

    def test_kind_budget_limits_nodes_through_the_cli(self, _):
        context = self.fake_context()
        context.evs.concepts["C3262"] = dict(context.evs.concepts["C3262"])
        context.evs.concepts["C3262"]["children"] = [
            {"code": "C2", "name": "Two"},
            {"code": "C3", "name": "Three"},
        ]
        complete_graph(context.evs)
        code, result, _ = self.run_cli(
            "traverse",
            "C3262",
            "--max-depth",
            "1",
            "--edge-type",
            "child",
            "--budget-per-kind",
            "1",
            context=context,
        )
        self.assertEqual(code, 0)
        self.assertEqual([node["code"] for node in result["nodes"]], ["C3262", "C2"])
        self.assertEqual(result["truncation"]["bound"], "kind_budget")

    def test_traverse_options_shape_the_result(self, _):
        def traverse(*options):
            code, result, _ = self.run_cli("traverse", "C3262", "--max-depth", "1", *options)
            self.assertEqual(code, 0)
            return result, sorted({edge["edge_type"] for edge in result["edges"]})

        self.assertEqual(traverse()[1], ["association", "child", "role"])
        self.assertEqual(traverse("--no-hierarchy")[1], ["association", "role"])
        self.assertEqual(traverse("--no-roles")[1], ["association", "child"])
        self.assertEqual(traverse("--no-associations")[1], ["child", "role"])
        self.assertEqual(
            traverse("--edge-type", "role", "--edge-type", "child")[1], ["child", "role"]
        )

        result, edge_types = traverse("--direction", "in", "--max-nodes", "40", "--max-edges", "50")
        self.assertEqual(edge_types, ["parent"])
        self.assertEqual(
            (result["max_depth"], result["max_nodes"], result["max_edges"]), (1, 40, 50)
        )

        result, _ = traverse("--relationship-name", "Disease_Has_Abnormal_Cell")
        self.assertEqual([edge["target_code"] for edge in result["edges"]], ["C4741", "C12922"])

        code, result, _ = self.run_cli("traverse", "C3262", "C40704", "--max-depth", "0")
        self.assertEqual((code, result["start_codes"]), (0, ["C3262", "C40704"]))

    def test_an_unreadable_json_argument_is_a_usage_error(self, _):
        for name, text in (
            ("no JSON", "{"),
            ("one level above the limit", "[" * 101 + "]" * 101),
            ("too deep to use", "[" * 3000 + "]" * 3000),
            ("too deep to read", "[" * 200_000),
        ):
            stderr = io.StringIO()
            with (
                self.subTest(name),
                patch.object(
                    sys, "argv", ["nci-sip-mcp", "harmonize-data-dictionary", "--filters", text]
                ),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as raised,
            ):
                main()
            self.assertEqual(raised.exception.code, 2)
            self.assertIn(
                "argument --filters: must be JSON that is not nested too deeply",
                " ".join(stderr.getvalue().split()),
            )

    def test_json_at_the_depth_limit_reaches_the_command(self, _):
        code, result, _ = self.run_cli(
            "harmonize-data-dictionary",
            '{"name": "sex"}',
            "--filters",
            "[" * 100 + "]" * 100,
        )
        self.assertEqual((code, result["error"]["code"]), (1, "invalid_request"))
        self.assertEqual(result["error"]["details"]["parameter"], "filters")

    def test_error_envelope_exits_one(self, _):
        for argv, error in (
            (["lookup", "C999"], "not_found"),
            (["search", "tumor"], "internal_error"),
            (["evaluate"], "internal_error"),
            (["traverse", "C3262", "--max-depth", "-1"], "invalid_request"),
        ):
            with self.subTest(argv=argv):
                code, result, _ = self.run_cli(*argv)
                self.assertEqual((code, result["error"]["code"]), (1, error))
                self.assertTrue(result["error"]["correlationId"])

    def test_invalid_configuration_names_the_variable(self, _):
        for variable, value in (
            ("NCI_SIP_TIMEOUT_SECONDS", "0"),
            ("NCI_SIP_EMBEDDING_PROVIDER", "bogus"),
            ("NCI_SIP_EMBEDDING_MODEL", "all-MiniLM-L6-v2"),
        ):
            with self.subTest(variable):
                code, result, _ = self.run_cli("release-info", context="real", **{variable: value})
                self.assertEqual((code, result["error"]["code"]), (1, "invalid_request"))
                message = result["error"]["message"]
                self.assertIn(variable, message)
                self.assertTrue(message.endswith("Fix the environment variable and rerun."))
                self.assertEqual(result["error"]["details"]["parameter"], variable)
                self.assertTrue(result["error"]["correlationId"])

    def test_a_bad_secret_is_reported_by_variable_and_appears_nowhere(self, _):
        for variable, value, leak_sentinel in (
            ("NCI_SIP_CADSR_CREDENTIAL", "no-colon-secret", "secret"),
            ("NCI_SIP_EVS_LICENSE_KEY", "bad key secret", "secret"),
            ("NCI_SIP_CADSR_CREDENTIAL", "operator:cadsr07", "cadsr07"),
            ("NCI_SIP_EVS_LICENSE_KEY", "evs0007", "evs0007"),
        ):
            with (
                self.subTest(variable, sentinel=leak_sentinel),
                self.assertLogs(level="DEBUG") as logs,
            ):
                logging.getLogger().debug("marker")
                code, result, stderr = self.run_cli(
                    "release-info", context="real", NCI_SIP_LOG_LEVEL="DEBUG", **{variable: value}
                )

                self.assertEqual((code, result["error"]["code"]), (1, "invalid_request"))
                self.assertEqual(result["error"]["details"]["parameter"], variable)
                reason = result["error"]["details"]["reason"]
                self.assertTrue(reason.startswith(variable))
                self.assertTrue(result["error"]["message"].startswith(reason))
                everything = json.dumps(result) + stderr + "\n".join(logs.output)
                self.assertNotIn(leak_sentinel, everything)

    def test_valid_secrets_appear_nowhere_on_success_or_startup_failure(self, _):
        occupied = self.path / "occupied"
        occupied.write_text("not a directory")
        secrets = {
            "NCI_SIP_EVS_LICENSE_KEY": "licence-key-4711",
            "NCI_SIP_CADSR_CREDENTIAL": "reviewer:hunter2-secret",
        }
        for label, context, data_dir, expected in (
            ("success", "fake", self.path, 0),
            ("startup failure", "real", occupied, 1),
        ):
            with self.subTest(label), self.assertLogs(level="DEBUG") as logs:
                logging.getLogger().debug("marker")
                code, result, stderr = self.run_cli(
                    "release-info",
                    context=context,
                    NCI_SIP_LOG_LEVEL="DEBUG",
                    NCI_SIP_DATA_DIR=str(data_dir),
                    **secrets,
                )

                self.assertEqual(code, expected)
                everything = json.dumps(result) + stderr + "\n".join(logs.output)
                for part in ("licence-key-4711", "hunter2", "reviewer"):
                    self.assertNotIn(part, everything)

    def test_a_setting_error_that_names_no_variable_has_no_parameter_detail(self, _):
        with patch("nci_sip_mcp.cli.Settings.from_env", side_effect=ValueError("odd")):
            code, result, _ = self.run_cli("release-info", context="real")

        self.assertEqual((code, result["error"]["code"]), (1, "invalid_request"))
        self.assertNotIn("details", result["error"])

    def test_startup_failures_are_reported_not_raised(self, _):
        occupied = self.path / "occupied"
        occupied.write_text("not a directory")
        corrupt = self.path / "corrupt"
        corrupt.mkdir()
        (corrupt / STORE_NAME).write_text("not a database" * 100)
        for label, data_dir in {
            "data dir is a file": occupied,
            "corrupt database": corrupt,
        }.items():
            with self.subTest(label), captured() as diagnostics:
                code, result, _ = self.run_cli(
                    "search", "tumor", context="real", NCI_SIP_DATA_DIR=str(data_dir)
                )
                self.assertEqual((code, result["error"]["code"]), (1, "internal_error"))
                self.assertNotIn(str(data_dir), result["error"]["message"])
                self.assertIn(str(data_dir / STORE_NAME), diagnostics.getvalue())
                self.assertNotIn("not a database", diagnostics.getvalue())

    def test_a_store_of_another_format_names_the_file_to_move_at_startup(self, _):
        index = open_test_index(self.path)
        activate_sample(index, [NEOPLASM])
        with closing(sqlite3.connect(index.store.path)) as conn:
            conn.execute("PRAGMA user_version = 6")
        code, result, _ = self.run_cli(
            "index-builds", context="real", NCI_SIP_DATA_DIR=str(self.path)
        )
        self.assertEqual((code, result["error"]["code"]), (1, "internal_error"))
        self.assertIn(f"Move `{STORE_NAME}` out", result["error"]["message"])
        self.assertNotIn(str(self.path), result["error"]["message"])

    def test_value_error_at_startup_is_reported(self, _):
        with (
            captured() as stream,
            patch("nci_sip_mcp.cli.Context", side_effect=ValueError("bad model name")),
        ):
            code, result, _ = self.run_cli("release-info", context="real")

        self.assertEqual((code, result["error"]["code"]), (1, "internal_error"))
        diagnostics = records(stream, "startup_failed")
        self.assertEqual(len(diagnostics), 1, stream.getvalue())
        diagnostic = diagnostics[0]
        self.assertEqual(
            set(diagnostic), {"timestamp", "level", "event", "correlationId", "errorType"}
        )
        self.assertEqual(diagnostic["level"], "DEBUG")
        self.assertEqual(diagnostic["errorType"], "ValueError")
        self.assertEqual(diagnostic["correlationId"], result["error"]["correlationId"])
        self.assertNotIn("bad model name", stream.getvalue())

    def test_serve_runs_the_server_and_keeps_stdout_for_the_protocol(self, _):
        server = MagicMock()
        with patch("nci_sip_mcp.cli.create_mcp", return_value=server) as create:
            code, printed, _ = self.run_cli("serve")

        self.assertEqual((code, printed), (0, None))
        server.run.assert_called_once_with()
        self.assertIsInstance(create.call_args.kwargs["context"], Context)

    def test_serve_validates_administrator_limits_before_starting(self, _):
        group = "NCI_SIP_API_MAX_CONCURRENT_CALLS"
        process = "NCI_SIP_MAX_CONCURRENT_CALLS"
        minimum = "NCI_SIP_API_MIN_PAUSE_SECONDS"
        # Exercise the dependent edges against non-default process and pause limits.
        for variable, low, high, other in (
            (group, 1, 16, {process: "16"}),
            ("NCI_SIP_HTTP_MAX_SESSIONS_PER_PRINCIPAL", 1, 100, {}),
            (process, 1, 40 - SERVER_WORKER_RESERVE, {group: "1"}),
            ("NCI_SIP_TOOL_STARTS_PER_SECOND", 1, 10_000, {}),
            (minimum, 1, 10, {"NCI_SIP_CALL_DEADLINE_SECONDS": "0.25"}),
            ("NCI_SIP_API_MAX_PAUSE_SECONDS", 3, 3600, {minimum: "3"}),
        ):
            for value in (low, high, low - 1, high + 1, "bad"):
                with (
                    self.subTest(variable=variable, value=value),
                    patch("nci_sip_mcp.cli.create_mcp") as create,
                ):
                    code, printed, stderr = self.run_cli("serve", **other, **{variable: str(value)})
                    if value in (low, high):
                        self.assertEqual((code, printed, stderr), (0, None, ""))
                        create.return_value.run.assert_called_once_with()
                    else:
                        self.assertEqual((code, printed), (1, None))
                        error = json.loads(stderr)["error"]
                        self.assertEqual(error["code"], "invalid_request")
                        self.assertEqual(error["details"]["parameter"], variable)
                        create.assert_not_called()

    def test_http_transport_can_be_selected_by_environment_or_cli_override(self, _):
        for arguments, environment in (
            ((), {"NCI_SIP_TRANSPORT": "streamable-http"}),
            (("--transport", "streamable-http"), {"NCI_SIP_TRANSPORT": "stdio"}),
        ):
            with self.subTest(arguments=arguments), patch("nci_sip_mcp.cli.run_http") as run:
                code, printed, stderr = self.run_cli("serve", *arguments, **environment)
            self.assertEqual((code, printed, stderr), (0, None, ""))
            self.assertEqual(run.call_args.args[0].transport, "streamable-http")

    def test_http_startup_failure_stays_on_stderr(self, _):
        with patch("nci_sip_mcp.cli.run_http", side_effect=OSError("cannot bind port")):
            code, printed, stderr = self.run_cli("serve", "--transport", "streamable-http")
        self.assertEqual((code, printed), (1, None))
        self.assertEqual(json.loads(stderr)["error"]["code"], "internal_error")

    def test_explicit_stdio_overrides_http_environment(self, _):
        with (
            patch("nci_sip_mcp.cli.create_mcp") as create,
            patch("nci_sip_mcp.cli.run_http") as http,
        ):
            code, printed, _ = self.run_cli(
                "serve", "--transport", "stdio", NCI_SIP_TRANSPORT="streamable-http"
            )
        self.assertEqual((code, printed), (0, None))
        self.assertEqual(create.call_args.args[0].transport, "stdio")
        http.assert_not_called()

    def test_required_http_auth_cannot_serve_stdio_whichever_way_stdio_is_chosen(self, _):
        for arguments, environment in (
            ((), {}),
            (("--transport", "stdio"), {"NCI_SIP_TRANSPORT": "streamable-http"}),
        ):
            with self.subTest(arguments=arguments), patch("nci_sip_mcp.cli.create_mcp") as create:
                code, printed, stderr = self.run_cli(
                    "serve", *arguments, NCI_SIP_HTTP_AUTH_MODE="required", **environment
                )
            error = json.loads(stderr)["error"]
            self.assertEqual((code, printed, error["code"]), (1, None, "invalid_request"))
            self.assertEqual(error["details"]["parameter"], "NCI_SIP_HTTP_AUTH_MODE")
            create.assert_not_called()

    def test_required_http_auth_does_not_stop_commands_that_never_serve(self, _):
        code, info, stderr = self.run_cli("release-info", NCI_SIP_HTTP_AUTH_MODE="required")

        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(info["selected_release"]["version"], "26.06e")

    def test_serve_failures_go_to_stderr(self, _):
        with patch("nci_sip_mcp.cli.create_mcp", side_effect=RuntimeError("mcp is missing")):
            code, printed, stderr = self.run_cli("serve")

        self.assertEqual((code, printed), (1, None))
        self.assertEqual(json.loads(stderr)["error"]["code"], "internal_error")
        self.assertIn("mcp is missing", stderr)

        code, printed, stderr = self.run_cli("serve", NCI_SIP_TIMEOUT_SECONDS="0")

        self.assertEqual((code, printed), (1, None))
        self.assertEqual(json.loads(stderr)["error"]["code"], "invalid_request")


class ProxyRoutingTest(ServerTestCase):
    def list_terminologies(self, base_url, proxy_url):
        # Start with the proxy environment in place before urllib's opener is built.
        with tempfile.TemporaryDirectory() as data_dir:
            return subprocess.run(
                [sys.executable, "-m", "nci_sip_mcp.cli", "list-terminologies"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                env={
                    "PYTHONPATH": str(Path(nci_sip_mcp.__file__).parents[1]),
                    "NCI_SIP_DATA_DIR": data_dir,
                    "NCI_SIP_EVS_BASE_URL": base_url,
                    "NCI_SIP_EVS_LICENSE_KEY": "evs-route-test-key",
                    "NCI_SIP_EVS_MAX_ATTEMPTS": "1",
                    "http_proxy": proxy_url,
                    "HTTP_PROXY": proxy_url,
                    "https_proxy": proxy_url,
                    "HTTPS_PROXY": proxy_url,
                },
            )

    def test_only_the_loopback_server_receives_the_local_request_and_key(self):
        server = self.serve(Reply(body=json.dumps([terminology_row()]).encode()))
        proxy = self.serve()

        process = self.list_terminologies(server.url, proxy.url)

        self.assertEqual(proxy.seen, [])
        self.assertEqual(
            [(path, headers.get("x-evsrestapi-license-key")) for path, headers in server.seen],
            [("/api/v1/metadata/terminologies", "evs-route-test-key")],
        )
        self.assertEqual(process.returncode, 0, process.stdout)

    def test_remote_https_still_uses_the_configured_proxy(self):
        proxy = self.serve(Reply(502))

        process = self.list_terminologies("https://upstream.invalid", proxy.url)

        self.assertEqual([path for path, _ in proxy.seen], ["upstream.invalid:443"])
        self.assertNotIn("x-evsrestapi-license-key", proxy.seen[0][1])
        self.assertEqual(process.returncode, 1, process.stdout)
        self.assertEqual(json.loads(process.stdout)["error"]["code"], "upstream_unavailable")


class ProcessTest(unittest.TestCase):
    def test_results_go_to_stdout_and_diagnostics_to_stderr(self):
        with tempfile.TemporaryDirectory() as data_dir:
            # The developer's own NCI_SIP_* settings must not reach the subprocess.
            inherited = {
                key: value for key, value in os.environ.items() if not key.startswith("NCI_SIP_")
            }
            process = subprocess.run(
                [sys.executable, "-m", "nci_sip_mcp.cli", "lookup", "oops"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                env={
                    **inherited,
                    "PYTHONPATH": str(Path(nci_sip_mcp.__file__).parents[1]),
                    "NCI_SIP_DATA_DIR": data_dir,
                },
            )

        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout)["error"]["code"], "invalid_request")
        records = [json.loads(line) for line in process.stderr.splitlines()]
        self.assertEqual([record["event"] for record in records], ["call_failed", "call_completed"])
        self.assertEqual(records[0]["responseCode"], "invalid_request")
        self.assertEqual(records[0]["level"], "WARNING")
        self.assertEqual(
            records[1]["correlationId"], json.loads(process.stdout)["error"]["correlationId"]
        )


class ServedCorrelationTest(unittest.TestCase):
    def test_a_served_process_gives_each_call_its_own_correlation_identifier(self):
        def line(method, number=None, **params):
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            return json.dumps(message | ({"id": number} if number else {})) + "\n"

        invalid = {"name": "get_concept", "arguments": {"code": "not a code"}}
        conversation = (
            line(
                "initialize",
                1,
                protocolVersion="2025-11-25",
                capabilities={},
                clientInfo={"name": "test", "version": "1"},
            )
            + line("notifications/initialized")
            + line("tools/call", 2, **invalid)
            + line("tools/call", 3, **invalid)
        )
        with tempfile.TemporaryDirectory() as data_dir:
            process = subprocess.Popen(
                [sys.executable, "-m", "nci_sip_mcp.cli", "serve", "--transport", "stdio"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                env={
                    "PYTHONPATH": str(Path(nci_sip_mcp.__file__).parents[1]),
                    "NCI_SIP_DATA_DIR": data_dir,
                },
            )
            stuck = threading.Timer(60, process.kill)
            stuck.start()
            self.addCleanup(stuck.cancel)
            with process:
                process.stdin.write(conversation)
                process.stdin.flush()
                answers = [json.loads(process.stdout.readline()) for _ in range(3)]
                process.stdin.close()
        errors = [answer["result"]["structuredContent"]["error"] for answer in answers[1:]]
        self.assertEqual({error["code"] for error in errors}, {"invalid_request"})
        self.assertEqual(len({error["correlationId"] for error in errors}), 2)


class CommandValidationTest(ServerFixture):
    def test_cli_requires_a_subcommand(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            cli.build_parser().parse_args([])
        self.assertEqual(raised.exception.code, 2)

    def test_cli_help_describes_each_registered_command(self):
        help_text = " ".join(cli.build_parser().format_help().split())
        for spec in SPECS:
            if spec.command:
                with self.subTest(command=spec.command):
                    self.assertIn(" ".join(spec.description.splitlines()[0].split()), help_text)


if __name__ == "__main__":
    unittest.main()
