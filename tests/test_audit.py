import asyncio
import base64
import hashlib
import json
import logging
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Barrier, get_ident
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import quote

import yaml
from mcp.shared.exceptions import MCPError
from mcp.types import JSONRPCMessage
from pydantic import TypeAdapter

from fakes import FakeSSIS, captured, catalogue_rows, concept, records
from nci_sip_mcp.audit import (
    _release_items,
    audited,
    compact,
    emit,
    hashed,
    secrets,
    summarise_result,
)
from nci_sip_mcp.bounds import Budget, RequestBudgetError, budgeted
from nci_sip_mcp.config import Settings, configure_logging
from nci_sip_mcp.context import Context
from nci_sip_mcp.errors import PlatformError, current_correlation_id, serialise
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.index_adapter import LocalIndexAdapter
from nci_sip_mcp.indexing import LocalIndex
from nci_sip_mcp.registry import SPECS, invoke
from nci_sip_mcp.server import _audit_requests, _tool_targets, _validate_inputs
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evs_client import FakeResponse, http_error
from test_http_client import Reply, ServerTestCase
from test_index import normalized
from test_server import ServerFixture, pinned


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


PLAIN = {"release": "plain", "codes": "plain"}


class AuditRecordTest(TestCase):
    def test_completion_counts_the_adapter_text_bytes_instead_of_reserializing_it(self):
        # Equivalent compact JSON spellings can occupy different numbers of bytes.
        text = r'{"label":"Caf\u00e9"}'
        with captured() as stream, audited("lookup", {}, {}, ()) as record:
            record.result = json.loads(text)
            summarise_result(record.result, text)

        (completion,) = records(stream)
        self.assertEqual(completion["resultSize"], len(text.encode("utf-8")))

    def test_completion_lists_each_distinct_resolved_release_once(self):
        first = {"terminology": "ncit", "version": "26.05e"}
        second = {"terminology": "ncit", "version": "26.06e"}
        with captured() as stream, audited("workflow", {}, {}, ()) as record:
            record.result = {
                "rows": [{"provenance": {"release": release}} for release in (first, second, first)]
            }

        (completion,) = records(stream)
        self.assertCountEqual(completion["release"]["resolved"], [first, second])

    def test_completion_deduplicates_embedded_withheld_keys_without_scanning_raw_payloads(self):
        def withheld(keys):
            return serialise(PlatformError("upstream_unavailable", "Retry later.", withheld=keys))

        with captured() as stream, audited("workflow", {}, {}, ()) as record:
            record.result = {
                "rows": [withheld(["served"]), withheld(["retryAfter", "served"])],
                "raw": withheld(["untrusted-key"]),
                "provenance": withheld(["untrusted-origin"]),
            }
        (completion,) = records(stream)
        self.assertEqual(completion["withheld"], ["retryAfter", "served"])
        self.assertEqual(completion["responseCode"], "ok")
        self.assertNotIn("untrusted", stream.getvalue())

    def test_a_source_object_that_looks_like_an_error_neither_fails_the_call_nor_reaches_it(self):
        forged = {
            "code": "upstream_unavailable",
            "message": "Retry later.",
            "details": {"withheld": ["source text"]},
        }
        for error in ("source text", None, 7, ["source text"], {"details": "source text"}, forged):
            with self.subTest(error=error):
                with captured() as stream, audited("lookup", {}, {}, ()) as record:
                    record.result = {"rows": [{"field": {"error": error}}]}
                (completion,) = records(stream)
                self.assertEqual(completion["responseCode"], "ok")
                self.assertNotIn("withheld", completion)

    def test_a_log_record_stays_one_line_for_every_line_separator(self):
        # str.splitlines and some log readers also end a line at these characters.
        text = "Café\x85\u2028\u2029"
        with captured() as stream, audited("lookup", {"code": text}, {"code": "plain"}, ()):
            pass
        (line,) = stream.getvalue().splitlines()
        self.assertEqual(json.loads(line)["parameters"]["code"], text)

    def test_nonfinite_numbers_are_strings_in_nested_audit_values(self):
        value = {"numbers": [float("inf"), float("-inf"), float("nan"), 1.5]}
        self.assertEqual(json.loads(compact(value)), {"numbers": ["inf", "-inf", "nan", 1.5]})

    def test_audit_json_keeps_finite_sequences_but_refuses_nonstandard_number_tokens(self):
        # Given tuples supported by the JSON encoder, serialization keeps finite values
        # but must fail rather than emit an unquoted Infinity token for other values.
        self.assertEqual(compact(("Café", 1.5)), '["Café",1.5]')
        with self.assertRaises(ValueError):
            compact((float("inf"),))

    def test_diagnostic_verbosity_does_not_disable_audit_records(self):
        logger = logging.getLogger("nci_sip_mcp.audit")
        self.addCleanup(logger.setLevel, logger.level)
        with captured() as stream, patch("nci_sip_mcp.config.logging.basicConfig"):
            configure_logging("ERROR")
            logging.getLogger("nci_sip_mcp").setLevel(logging.ERROR)
            with audited("lookup", {}, {}, ()) as record:
                record.result = {}

        (result,) = records(stream)
        self.assertEqual((result["level"], result["status"]), ("INFO", "ok"))

    def test_latency_is_reported_in_milliseconds(self):
        with (
            captured() as stream,
            patch("nci_sip_mcp.audit.time.perf_counter", return_value=10.25),
            audited("lookup", {}, {}, ()) as record,
        ):
            record.started = 10
            record.result = {}

        (result,) = records(stream)
        self.assertEqual(result["elapsedMs"], 250)

    def test_every_registered_parameter_has_an_explicit_audit_class(self):
        for spec in SPECS:
            with self.subTest(spec.operation):
                self.assertEqual(set(spec.audit), {p.name for p in spec.parameters})
                self.assertLessEqual(set(spec.audit.values()), {"plain", "hash"})

    def test_known_free_text_and_undeclared_fields_are_hashed(self):
        arguments = {"query": "kinase inhibition", "code": "C1", "new field": "private text"}
        with (
            captured() as stream,
            audited("search", arguments, {"query": "hash", "code": "plain"}, ()) as record,
        ):
            record.result = {"results": []}

        (result,) = records(stream)
        expected = hashlib.sha256(b'"kinase inhibition"').hexdigest()
        self.assertEqual(result["parameters"]["query"], {"sha256": expected})
        self.assertEqual(result["parameters"]["code"], "C1")
        self.assertEqual(result["parameters"][compact(hashed("new field"))], hashed("private text"))
        for text in ("kinase inhibition", "new field", "private text"):
            self.assertNotIn(text, stream.getvalue())

    def test_secrets_are_removed_at_the_boundary_including_nested_metadata(self):
        key, credential = "audit-key-canary", "user:audit-password-canary"
        basic = base64.b64encode(credential.encode()).decode()
        with (
            captured() as stream,
            audited(
                "lookup",
                {"code": key},
                {"code": "plain"},
                secrets(key, credential),
                key,
            ) as record,
        ):
            record.result = {
                "provenance": {"release": {"identifier": credential}},
                "truncation": {"perKind": {key: [basic]}},
            }
            emit(
                logging.getLogger("nci_sip_mcp.test"),
                logging.WARNING,
                "diagnostic",
                details={key: [credential, basic]},
            )
            logging.getLogger("nci_sip_mcp.external").warning("external canary")

        for secret in (key, credential, basic, "audit-password-canary"):
            self.assertNotIn(secret, stream.getvalue())
        (result,) = records(stream)
        self.assertEqual(result["parameters"]["code"], "[redacted]")
        self.assertEqual(result["correlationId"], "[redacted]")
        self.assertEqual(result["release"]["resolved"], [{"identifier": "[redacted]"}])

    def test_external_diagnostics_are_structured_without_messages_or_tracebacks(self):
        # An external log retains its creation time and the surrounding call's correlation,
        # without admitting the logger's arbitrary message or exception text.
        with (
            captured() as stream,
            audited("lookup", {}, {}, (), "external-diagnostic"),
            patch("logging.time.time_ns", return_value=946684800000000000),
        ):
            try:
                raise RuntimeError("exception canary")
            except RuntimeError:
                logging.getLogger("nci_sip_mcp.external").exception("caller query canary")

        (result,) = records(stream, "diagnostic")
        self.assertEqual(result["messageHash"], hashed("caller query canary")["sha256"])
        self.assertEqual(result["level"], "ERROR")
        self.assertEqual(result["timestamp"], "2000-01-01T00:00:00+00:00")
        self.assertEqual(result["correlationId"], "external-diagnostic")
        self.assertNotIn("canary", stream.getvalue())

    def test_raw_payload_metadata_is_not_mistaken_for_a_release(self):
        with captured() as stream, audited("lookup", {}, {}, ()) as record:
            record.result = {"raw": {"provenance": None}, "upstream": {"provenance": "opaque"}}

        (result,) = records(stream)
        self.assertEqual(result["release"]["resolved"], [])
        self.assertEqual(result["status"], "ok")


def compact_text(value):
    """The one text form a client receives, written out independently of `compact`."""
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


class AuditAdapterTest(ServerFixture):
    def test_the_thread_that_serves_health_never_walks_through_an_answer(self):
        walked = []

        def walk(value):
            walked.append(get_ident())
            return _release_items(value)

        async def interaction(client):
            await client.call_tool("get_concept", pinned(code="C3262"))
            return get_ident()

        with (
            captured() as stream,
            patch("nci_sip_mcp.server.configure_logging"),
            patch("nci_sip_mcp.audit._release_items", walk),
        ):
            serving = self.session(interaction)
        (completion,) = records(stream)
        self.assertEqual(
            [item["identifier"] for item in completion["release"]["resolved"]], ["26.06e"]
        )
        self.assertNotEqual(walked, [])
        self.assertNotIn(serving, walked)

    def test_a_resource_read_that_repeats_the_cadsr_credential_does_not_log_it(self):
        credential = "canary-user:canary-password"
        self.settings = replace(self.settings, cadsr_credential=credential)
        self.context.settings = self.settings
        for form, text in (
            ("whole", credential),
            ("header", base64.b64encode(credential.encode()).decode()),
            ("password", "canary-password"),
        ):
            with self.subTest(form=form), captured() as stream:
                with self.assertRaises(MCPError):
                    self.read(f"ncit://concept/26.06e/{quote(text, safe='')}")
                self.assertNotIn(text, stream.getvalue())
                (failure,), (completion,) = records(stream, "call_failed"), records(stream)
                self.assertEqual(completion["parameters"]["code"], "[redacted]")
                self.assertEqual([failure["tool"], completion["tool"]], ["concept_resource"] * 2)

    def test_non_object_tool_arguments_are_refused_and_hashed_without_disclosure(self):
        async def rejected(client, arguments):
            wire = {
                "method": "tools/call",
                "params": {"name": "get_concept", "arguments": arguments},
            }
            options = {}
            client.session._stamp(wire, options)
            return await client.session._dispatcher.send_raw_request(
                "tools/call", wire["params"], options
            )

        for arguments in (["private-argument-canary"], "private-argument-canary", None, 7):
            with self.subTest(arguments=arguments), captured() as stream:
                result = self.session(
                    lambda client, arguments=arguments: rejected(client, arguments)
                )
                self.assertTrue(result["isError"])
                error = result["structuredContent"]["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertEqual(error["details"]["parameter"], "arguments")
                self.assertEqual(
                    error["message"],
                    "Input should be a valid dictionary or instance of get_conceptArguments. "
                    "Correct the argument and call again.",
                )
                (record,) = records(stream)
                self.assertEqual(record["responseCode"], "invalid_request")
                self.assertEqual(record["correlationId"], error["correlationId"])
                self.assertEqual(
                    record["parameters"], {compact(hashed("arguments")): hashed(arguments)}
                )
                self.assertNotIn("private-argument-canary", stream.getvalue())
                self.assertEqual(self.evs.calls, [])

    def test_a_call_with_too_many_unknown_arguments_is_audited_as_one_entry(self):
        def refused(count):
            unknown = {f"private{i}": i for i in range(count)}
            arguments = {"code": "C3262"} | unknown
            with captured() as stream:
                result = self.session(lambda client: client.call_tool("get_concept", arguments))
            self.assertEqual(result.structured_content["error"]["code"], "invalid_request")
            self.assertNotIn("private", stream.getvalue())
            (record,) = records(stream)
            return unknown, record["parameters"]

        unknown, audited_each = refused(32)
        self.assertEqual(
            audited_each,
            {"code": "C3262"} | {compact(hashed(k)): hashed(v) for k, v in unknown.items()},
        )
        unknown, audited_once = refused(33)
        self.assertEqual(
            audited_once,
            {"code": "C3262", "unclassifiedArguments": {"count": 33} | hashed(unknown)},
        )

    def test_long_or_unencodable_plain_text_is_audited_by_its_hash(self):
        for value in ({"x": "9" * 300}, ["9"] * 1001, [["9" * 300]], ["9" * 256] * 200):
            with captured() as stream, audited("lookup", {"codes": value}, PLAIN, ()) as record:
                record.result = {}
            self.assertEqual(records(stream)[0]["parameters"], {"codes": hashed(value)})
        for text in ("9" * 257, "9\ud800"):
            with self.subTest(length=len(text)):
                arguments = {"release": text, "codes": ["C1", text]}
                with captured() as stream, audited("lookup", arguments, PLAIN, ()) as record:
                    record.result = {}
                (completion,) = records(stream)
                self.assertEqual(
                    completion["parameters"],
                    {"release": hashed(text), "codes": ["C1", hashed(text)]},
                )
        with captured() as stream, audited("lookup", {"release": "9" * 256}, PLAIN, ()) as record:
            record.result = {}
        self.assertEqual(records(stream)[0]["parameters"], {"release": "9" * 256})

    def test_text_with_half_of_a_surrogate_pair_is_refused_as_input_and_audited(self):
        for tool, arguments, parameter in (
            ("search_concepts", {"query": "a\ud800b", "mode": "lexical"}, "query"),
            ("search_concepts", {"query": "a\ud800b", "mode": "semantic"}, "query"),
            ("match_value_meanings", {"values": ["male", "\udfff"]}, "values"),
        ):
            with (
                self.subTest(tool=tool, parameter=parameter),
                patch("nci_sip_mcp.http_client._open") as sent,
                captured() as stream,
            ):
                failed, body = self.call(tool, **arguments)
                self.assertTrue(failed)
                self.assertEqual(body["error"]["code"], "invalid_request")
                self.assertEqual(body["error"]["details"]["parameter"], parameter)
                (record,) = records(stream)
                self.assertEqual(record["responseCode"], "invalid_request")
                sent.assert_not_called()
        self.assertEqual(self.evs.calls, [])

    def test_explicit_mcp_release_audit_does_not_claim_a_discovery_channel(self):
        for channel in ("monthly", "weekly"):
            self.settings = replace(self.settings, release_channel=channel)
            self.context.settings = self.settings
            for code, failed in (("C3262", False), ("C999", True)):
                correlation = f"explicit-{channel}-{code}"
                with self.subTest(channel=channel, code=code), captured() as stream:
                    result = self.session(
                        lambda client, code=code, correlation=correlation: client.call_tool(
                            "get_concept", pinned(code=code), meta={"correlationId": correlation}
                        )
                    )
                    (record,) = records(stream)
                    content = result.structured_content
                    self.assertEqual(result.is_error, failed, content)
                    if failed:
                        self.assertEqual(content["error"]["code"], "not_found")
                        self.assertEqual(content["error"]["correlationId"], correlation)
                    else:
                        self.assertEqual(content["code"], code)
                        self.assertEqual(content["provenance"]["release"]["identifier"], "26.06e")
                        self.assertNotIn("channel", content["provenance"]["release"])
                    self.assertEqual(record["correlationId"], correlation)
                    self.assertEqual(record["release"]["selection"], "explicit")
                    self.assertNotIn("channel", record["release"]["selected"])
                    self.assertEqual(
                        record["release"]["selected"],
                        {"terminology": "ncit", "version": "26.06e", "date": None},
                    )
        self.assertFalse(any(call[0] == "get_terminologies" for call in self.evs.calls))

    def test_mcp_runtime_error_is_recorded_before_the_sdk_handles_it(self):
        self.evs.errors["get_concept"] = RuntimeError("runtime canary")
        with captured() as stream:
            result = self.session(
                lambda client: client.call_tool("get_concept", pinned(code="C3262"))
            )

        (record,) = records(stream)
        self.assertTrue(result.is_error)
        self.assertEqual(record["errorType"], "RuntimeError")
        self.assertEqual(record["status"], "error")
        self.assertNotIn("runtime canary", stream.getvalue())

    def test_mcp_emits_one_record_with_the_result_size_release_and_caller_identifier(self):
        self.evs.concepts["C3262"] = dict(self.evs.concepts["C3262"], name="Café")
        with captured() as stream:
            result = self.session(
                lambda client: client.call_tool(
                    "get_concept", pinned(code="C3262"), meta={"correlationId": "caller-audit"}
                )
            )

        (record,) = records(stream)
        content = result.structured_content
        self.assertEqual(record["correlationId"], content["provenance"]["correlationId"])
        self.assertEqual(record["correlationId"], "caller-audit")
        self.assertEqual(record["tool"], "get_concept")
        self.assertEqual(record["target"], {"terminology": "ncit"})
        self.assertEqual(
            record["release"],
            {
                "requested": "26.06e",
                "resolved": [content["provenance"]["release"]],
                "selection": "explicit",
                "selected": {
                    "terminology": "ncit",
                    "version": "26.06e",
                    "date": None,
                },
            },
        )
        text = result.content[0].text
        self.assertEqual(json.loads(text), content)
        self.assertEqual(text, compact_text(content))
        self.assertEqual(record["resultSize"], len(text.encode("utf-8")))
        self.assertEqual(
            (record["status"], record["responseCode"], record["outboundRequests"]), ("ok", "ok", 0)
        )
        self.assertGreaterEqual(record["elapsedMs"], 0)
        self.assertIsNotNone(datetime.fromisoformat(record["timestamp"]).tzinfo)
        self.assertRegex(record["timestamp"], r"Z\Z")
        self.assertNotIn("Café", stream.getvalue())

    def test_mcp_call_without_arguments_does_not_invent_audit_parameters(self):
        with captured() as stream:
            self.session(lambda client: client.call_tool("list_terminologies"))

        (record,) = records(stream)
        self.assertEqual(record["parameters"], {})

    def test_schema_rejection_is_one_record_with_generated_correlation_and_no_request(self):
        with captured() as stream:
            result = self.session(lambda client: client.call_tool("get_concept", {"code": "C3262"}))

        (record,) = records(stream)
        self.assertTrue(result.is_error)
        self.assertEqual(record["responseCode"], "invalid_request")
        self.assertEqual(record["status"], "error")
        self.assertEqual(
            record["correlationId"], result.structured_content["error"]["correlationId"]
        )
        self.assertTrue(record["correlationId"])
        (failure,) = records(stream, "call_failed")
        self.assertEqual(
            (failure["tool"], failure["responseCode"], failure["correlationId"]),
            ("get_concept", "invalid_request", result.structured_content["error"]["correlationId"]),
        )
        self.assertEqual(record["outboundRequests"], 0)
        self.assertEqual(self.evs.calls, [])
        text = result.content[0].text
        self.assertEqual(text, compact_text(result.structured_content))
        self.assertEqual(record["resultSize"], len(text.encode("utf-8")))

    def test_overflowing_json_number_keeps_audit_json_valid(self):
        wire = (
            '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":'
            '{"name":"get_concept_neighborhood","arguments":'
            '{"terminology":"ncit","release":"26.06e","code":"C1","depth":1e999}}}'
        )
        message = TypeAdapter(JSONRPCMessage).validate_json(wire)

        async def run():
            ctx = SimpleNamespace(method=message.method, params=message.params, meta={})
            targets = _tool_targets("unified")

            async def unexpected_call(ctx):
                raise AssertionError("Invalid arguments reached the handler")

            async def validate(ctx):
                return await _validate_inputs(targets)(ctx, unexpected_call)

            return await _audit_requests(targets, (), protected=False)(ctx, validate)

        def reject_constant(value):
            raise AssertionError(f"Non-JSON numeric constant: {value}")

        with captured() as stream:
            result = asyncio.run(run())
        self.assertEqual(result["structuredContent"]["error"]["code"], "invalid_request")
        entries = [
            json.loads(line, parse_constant=reject_constant)
            for line in stream.getvalue().splitlines()
        ]
        self.assertEqual(sum(row["event"] == "call_completed" for row in entries), 1)

    def test_expected_error_keeps_its_code_but_logs_no_exception_message(self):
        self.evs.errors["get_concept"] = UpstreamUnavailableError("upstream private canary")
        with captured() as stream:
            failed, result = self.call("get_concept", code="C3262")

        (record,) = records(stream)
        self.assertTrue(failed)
        self.assertEqual(record["responseCode"], result["error"]["code"])
        self.assertEqual(record["responseCode"], "upstream_unavailable")
        self.assertNotIn("upstream private canary", stream.getvalue())

    def test_unexpected_errors_propagate_and_do_not_contaminate_the_next_call(self):
        self.evs.errors["get_concept"] = RuntimeError("bug canary")
        with captured() as stream:
            with self.assertRaisesRegex(RuntimeError, "bug canary"):
                invoke(self.context, "get_concept", **pinned(code="C3262"))
            self.evs.errors.clear()
            result = invoke(self.context, "get_concept", **pinned(code="C3262"))

        failure, success = records(stream)
        self.assertEqual(
            (failure["status"], failure["errorType"], failure["resultSize"]),
            ("error", "RuntimeError", None),
        )
        self.assertNotEqual(failure["correlationId"], success["correlationId"])
        self.assertEqual(success["correlationId"], result["provenance"]["correlationId"])
        self.assertIsNone(current_correlation_id())
        self.assertNotIn("bug canary", stream.getvalue())

    def test_truncation_is_copied_with_per_kind_counts(self):
        with captured() as stream:
            failed, result = self.call("get_concept_neighborhood", code="C3262", maxNodes=1)

        (record,) = records(stream)
        self.assertFalse(failed)
        self.assertTrue(result["truncation"]["occurred"])
        self.assertIn("perKind", result["truncation"])
        self.assertEqual(record["truncation"], result["truncation"])
        self.assertEqual(len(record["release"]["resolved"]), 1)

    def test_empty_index_search_has_zero_requests_and_hashed_query(self):
        invoke(self.context, "index_codes", ["C3262"])
        with captured() as stream:
            result = invoke(self.context, "search", "absent-query-canary", mode="bm25")

        (record,) = records(stream)
        self.assertEqual(result["hits"], [])
        self.assertEqual(record["outboundRequests"], 0)
        self.assertEqual(record["truncation"], {"occurred": False})
        self.assertEqual(record["release"]["resolved"], [result["provenance"]["release"]])
        self.assertNotIn("absent-query-canary", stream.getvalue())

    def test_release_mismatch_records_the_requested_release_and_error(self):
        invoke(self.context, "index_codes", ["C3262"])
        with captured() as stream:
            result = invoke(
                self.context, "search_concepts", "ncit", "query-canary", "old", mode="semantic"
            )

        (record,) = records(stream)
        self.assertEqual(result["error"]["code"], "release_mismatch")
        self.assertEqual(record["release"]["requested"], "old")
        self.assertEqual(record["responseCode"], "release_mismatch")
        self.assertNotIn("query-canary", stream.getvalue())

    def test_resource_and_concurrent_mcp_calls_each_have_their_own_record(self):
        async def calls(client):
            return await asyncio.gather(
                client.call_tool(
                    "get_concept", pinned(code="C3262"), meta={"correlationId": "one"}
                ),
                client.call_tool(
                    "get_concept", pinned(code="C4741"), meta={"correlationId": "two"}
                ),
            )

        with captured() as stream:
            self.session(calls)
            resource = self.read("ncit://concept/26.06e/C3262")

        found = records(stream)
        self.assertEqual(len(found), 3)
        by_id = {record["correlationId"]: record for record in found}
        self.assertEqual(by_id["one"]["parameters"]["code"], "C3262")
        self.assertEqual(by_id["two"]["parameters"]["code"], "C4741")
        self.assertEqual(by_id[resource["provenance"]["correlationId"]]["tool"], "concept_resource")


class AuditHttpTest(ServerTestCase):
    def test_split_batches_count_every_actual_attempt(self):
        root = concept(
            "C1",
            active=True,
            children=[{"code": "C2", "name": "Two"}, {"code": "C3", "name": "Three"}],
        )
        server = self.serve(
            Reply(body=json.dumps(catalogue_rows("role")).encode()),
            Reply(body=json.dumps(catalogue_rows("association")).encode()),
            Reply(body=json.dumps([root]).encode()),
            Reply(body=b"x" * 2000),
            Reply(body=json.dumps([concept("C2", active=True)]).encode()),
            Reply(body=json.dumps([concept("C3", active=True)]).encode()),
        )
        with tempfile.TemporaryDirectory() as directory:
            context = Context(
                Settings(data_dir=Path(directory)),
                evs=EVSClient(server.url, max_response_bytes=1000, user_agent=product_user_agent()),
            )
            with captured() as stream:
                result = invoke(
                    context,
                    "get_concept_neighborhood",
                    **pinned(code="C1", depth=1, kinds=["child"]),
                )

        (record,) = records(stream)
        self.assertEqual([node["code"] for node in result["nodes"]], ["C1", "C2", "C3"])
        self.assertEqual(record["outboundRequests"], 6)
        self.assertEqual(len(server.seen), 6)
        self.assertTrue(
            all(
                headers["x-correlation-id"] == record["correlationId"] for _, headers in server.seen
            )
        )

    def test_retries_count_actual_requests_and_share_correlation(self):
        server = self.serve(Reply(429, headers={"Retry-After": "0"}))
        client = self.client(server)
        with captured() as stream, audited("lookup", {}, {}, (), "http-correlation") as record:
            record.result = client.get_json("/x")

        (result,) = records(stream)
        self.assertEqual(result["outboundRequests"], len(server.seen))
        self.assertEqual(result["outboundRequests"], 2)
        self.assertEqual(
            {headers["x-correlation-id"] for _, headers in server.seen}, {"http-correlation"}
        )
        self.assertEqual(
            {json.loads(line)["correlationId"] for line in stream.getvalue().splitlines()},
            {"http-correlation"},
        )

    def test_budget_refusal_is_not_an_outbound_attempt(self):
        server = self.serve(Reply(503))
        client = self.client(server)
        with (
            captured() as stream,
            self.assertRaises(RequestBudgetError),
            audited("walk", {}, {}, ()),
            budgeted(Budget(requests=1)),
        ):
            client.get_json("/x")

        (record,) = records(stream)
        self.assertEqual(record["outboundRequests"], 1)
        self.assertEqual(len(server.seen), 1)

    def test_shared_client_counts_are_isolated_across_concurrent_calls(self):
        server = self.serve()
        client = self.client(server)
        barrier = Barrier(2)

        def run(count):
            with audited("walk", {}, {}, (), str(count)) as record:
                barrier.wait(timeout=5)
                for _ in range(count):
                    record.result = client.get_json("/x")

        with captured() as stream, ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(run, [1, 2]))

        self.assertEqual(
            {record["correlationId"]: record["outboundRequests"] for record in records(stream)},
            {"1": 1, "2": 2},
        )
        self.assertEqual(len(server.seen), 3)


ROOT = Path(__file__).resolve().parents[1]
TOOLS = yaml.safe_load((ROOT / "spec/tools.yaml").read_text())


def _free_text_roots(tool: str) -> set[str]:
    # The specification's free-text argument names, without index or path suffixes.
    return {p.split("[")[0].split(".")[0] for p in TOOLS[tool].get("free_text", [])}


# Parameters whose values are free text or opaque (audited as a SHA-256 digest); every other
# parameter of these tools is an identifier, a closed value or a number, audited in the clear.
HASHED = {
    "get_form": {"keyword"},
    "get_permissible_value": set(),
    "get_code_map": {"targetContext", "cursor"},
    "match_data_elements": {"entities", "modelVariant", "filters"},
    "match_value_meanings": {"values"},
    "get_data_element": {"longName", "questionText"},
    "list_contexts": {"cursor"},
    "list_classification_schemes": {"context", "cursor"},
    "resolve_registry_release": set(),
}


class CaDSRAuditClassificationTest(TestCase):
    def test_each_cadsr_parameter_has_the_specification_audit_class(self):
        tools = {spec.name: spec for spec in SPECS if spec.group == "cadsr" and spec.name in TOOLS}
        self.assertEqual(set(tools), set(HASHED))
        for name, spec in tools.items():
            # The specification's free-text arguments are hashed; the table may hash more
            # (identifiers that correlate callers), never less.
            self.assertLessEqual(_free_text_roots(name), HASHED[name], name)
            for parameter in spec.parameters:
                with self.subTest(tool=name, parameter=parameter.name):
                    expected = "hash" if parameter.name in HASHED[name] else "plain"
                    self.assertEqual(spec.audit.get(parameter.name), expected)

    def test_data_element_resource_identifiers_are_plain_audit_fields(self):
        patterns = TOOLS["get_data_element"]["patterns"]
        resources = [
            spec for spec in SPECS if spec.uri and spec.uri.startswith("cadsr://data-element/")
        ]
        self.assertEqual(len(resources), 2)
        for spec in resources:
            with self.subTest(uri=spec.uri):
                self.assertTrue(all(parameter.name in patterns for parameter in spec.parameters))
                self.assertEqual(
                    spec.audit, {parameter.name: "plain" for parameter in spec.parameters}
                )


def digest_record(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return {"sha256": hashlib.sha256(encoded.encode()).hexdigest()}


class RegistryAuditPrivacyTest(ServerFixture):
    def test_classification_context_is_hashed_in_the_completion_target(self):
        context = "private-classification-context"
        with captured() as stream:
            result = invoke(self.context, "list_classification_schemes", context=context)

        self.assertEqual(result["error"]["code"], "capability_unavailable")
        (record,) = records(stream)
        self.assertEqual(record["target"], {"context": digest_record(context)})
        self.assertNotIn(context, stream.getvalue())

    def test_search_cursor_is_hashed_even_when_the_option_is_refused(self):
        cursor = "private-cursor-canary"
        with captured() as stream:
            result = invoke(
                self.context, "search_concepts", "ncit", "26.06e", "Neoplasm", cursor=cursor
            )
        self.assertEqual(result["error"]["code"], "invalid_request")
        (record,) = records(stream)
        self.assertEqual(record["parameters"]["cursor"], digest_record(cursor))
        self.assertNotIn(cursor, stream.getvalue())

    def test_legacy_relationship_filter_is_hashed_in_completion_record(self):
        names = ["Disease_Has_Abnormal_Cell"]
        with captured() as stream:
            result = invoke(
                self.context, "traverse", ["C3262"], max_depth=1, relationship_names=names
            )
        self.assertEqual([edge["target_code"] for edge in result["edges"]], ["C4741", "C12922"])
        (record,) = records(stream)
        self.assertEqual(record["parameters"]["relationship_names"], digest_record(names))
        self.assertNotIn(names[0], stream.getvalue())

    def test_invisible_tool_names_and_arguments_are_hashed(self):
        async def rejected(_):
            return {"isError": True}

        request = SimpleNamespace(
            method="tools/call",
            params={"name": "get_concept", "arguments": {"code": "C3262"}},
            meta={"correlationId": "hidden-tool"},
        )
        with captured() as stream:
            result = asyncio.run(
                _audit_requests(_tool_targets("cadsr"), (), protected=False)(request, rejected)
            )
        self.assertEqual(result, {"isError": True})
        (record,) = records(stream)
        self.assertEqual(
            record["tool"], json.dumps(digest_record("get_concept"), separators=(",", ":"))
        )
        self.assertEqual(list(record["parameters"].values()), [digest_record("C3262")])
        self.assertEqual(record["correlationId"], "hidden-tool")


class IndexStorageProtocolTest(ServerFixture):
    message = (
        "Index storage is unavailable. Check that the index file is readable and writable "
        "and that nothing else holds it."
    )

    def index_at(self, path, *, credentials=False):
        provider = self.context.embedding_provider
        self.settings = replace(
            self.settings,
            data_dir=path,
            evs_license_key="license-secret-4711" if credentials else None,
            cadsr_credential="operator:password-secret-6722" if credentials else None,
        )
        index = LocalIndex(path)
        index.upsert_concepts(
            normalized([concept("C3262", "Neoplasm", active=True)]), None, provider
        )
        self.context = Context(
            self.settings, evs=self.evs, index=LocalIndexAdapter(index), embedding_provider=provider
        )
        return index

    def fault(self, index, kind):
        if kind == "corrupt":
            index.db_path.write_bytes(b"not a database" * 100)
            return nullcontext()
        if kind == "cannot_open":
            index.db_path.unlink()
            index.db_path.mkdir()
            return nullcontext()
        failure = sqlite3.OperationalError("sqlite-diagnostic-canary")
        failure.sqlite_errorcode = {
            "locked": sqlite3.SQLITE_BUSY,
            "readonly": sqlite3.SQLITE_READONLY,
        }[kind]
        return patch.object(sqlite3, "connect", side_effect=failure)

    def test_index_storage_mcp_error_excludes_private_path_and_sqlite_text(self):
        base = self.settings.data_dir
        for kind in ("corrupt", "cannot_open", "locked", "readonly"):
            index = self.index_at(base / kind / "secret-directory-canary")
            with self.subTest(kind=kind), self.fault(index, kind), captured():
                result = self.session(
                    lambda client: client.call_tool(
                        "search_concepts",
                        pinned(query="Neoplasm", mode="semantic"),
                        meta={"correlationId": "storage-error"},
                    )
                )
                self.assertTrue(result.is_error, result.structured_content)
                error = result.structured_content["error"]
                self.assertEqual(
                    error,
                    {
                        "code": "internal_error",
                        "message": self.message,
                        "correlationId": "storage-error",
                    },
                )
                wire = json.dumps(result.structured_content) + result.content[0].text
                self.assertNotIn(str(index.db_path), wire)
                self.assertNotIn("secret-directory-canary", wire)
                self.assertNotIn("sqlite-diagnostic-canary", wire)
        self.index_at(base / "healthy")
        valid = self.session(
            lambda client: client.call_tool(
                "search_concepts", pinned(query="Neoplasm", mode="semantic")
            )
        )
        self.assertFalse(valid.is_error, valid.structured_content)
        self.assertEqual(valid.structured_content["results"][0]["concept"]["code"], "C3262")

    def test_index_resource_error_excludes_private_path_and_sqlite_text(self):
        index = self.index_at(self.settings.data_dir / "secret-resource-directory")
        with self.fault(index, "corrupt"), captured(), self.assertRaises(MCPError) as raised:
            self.read("ncit://index/manifest/26.06e")
        text = str(raised.exception)
        self.assertIn("internal_error", text)
        self.assertIn(self.message, text)
        self.assertNotIn(str(index.db_path), text)
        self.assertNotIn("secret-resource-directory", text)
        self.assertNotIn("not a database", text)

    def test_index_file_diagnostic_is_private_structured_and_credential_redacted(self):
        path = self.settings.data_dir / "license-secret-4711" / "password-secret-6722"
        index = self.index_at(path, credentials=True)
        with self.fault(index, "corrupt"), captured() as stream:
            result = self.session(
                lambda client: client.call_tool(
                    "search_concepts",
                    pinned(query="Neoplasm", mode="hybrid"),
                    meta={"correlationId": "storage-private"},
                )
            )
        self.assertTrue(result.is_error, result.structured_content)
        public = json.dumps(result.structured_content) + result.content[0].text
        for secret in ("license-secret-4711", "password-secret-6722"):
            self.assertNotIn(secret, public)
            self.assertNotIn(secret, stream.getvalue())
        diagnostics = records(stream, "index_storage_failed")
        self.assertEqual(len(diagnostics), 1, stream.getvalue())
        record = diagnostics[0]
        self.assertEqual(
            set(record), {"timestamp", "level", "event", "correlationId", "errorType", "indexFile"}
        )
        self.assertEqual(record["level"], "ERROR")
        self.assertEqual(record["errorType"], "IndexStorageError")
        self.assertEqual(record["correlationId"], "storage-private")
        self.assertEqual(
            record["indexFile"],
            str(index.db_path)
            .replace("license-secret-4711", "[redacted]")
            .replace("password-secret-6722", "[redacted]"),
        )
        self.assertNotIn("not a database", stream.getvalue())


class AuditDiagnosticPrivacyTest(TestCase):
    def test_request_and_retry_diagnostics_hash_each_original_value(self):
        client = EVSClient(
            "https://example.invalid", retry_backoff_seconds=0, user_agent=product_user_agent()
        ).http
        path = "/private-path-canary"
        reason = f"EVS request failed for {path}: HTTP 503 Service Unavailable"
        with (
            captured() as stream,
            patch(
                "nci_sip_mcp.http_client._open", side_effect=[http_error(503), FakeResponse(b"{}")]
            ),
        ):
            self.assertEqual(client.get_json(path), {})
        attempts = records(stream, "upstream_request")
        self.assertEqual([row["urlHash"] for row in attempts], [digest(client.base_url + path)] * 2)
        (retry,) = records(stream, "upstream_request_retry")
        self.assertEqual(retry["pathHash"], digest(path))
        self.assertEqual(retry["reasonHash"], digest(reason))
        for value in (client.base_url, path, reason):
            self.assertNotIn(value, stream.getvalue())

    def test_password_alone_is_redacted_from_a_diagnostic(self):
        with captured() as stream, audited("lookup", {}, {}, secrets(None, "user:pw123")):
            emit(logging.getLogger("nci_sip_mcp.test"), logging.WARNING, "canary", value="pw123")
        self.assertEqual(records(stream, "canary")[0]["value"], "[redacted]")
        self.assertNotIn("pw123", stream.getvalue())

    def test_diagnostic_redacts_complete_credential_echoes(self):
        for case, credential, echo in (
            # Redact the whole credential before its password substring so no login is left.
            ("whole credential", "operator:synthetic-password", "operator:synthetic-password"),
            ("password with colon", "operator:open:sesame", "open:sesame"),
        ):
            with self.subTest(case=case), captured() as stream:
                with audited("lookup", {}, {}, secrets(None, credential)):
                    emit(
                        logging.getLogger("nci_sip_mcp.test"),
                        logging.WARNING,
                        "credential_echo",
                        value=f"login {echo} failed",
                    )
                (diagnostic,) = records(stream, "credential_echo")
                self.assertEqual(diagnostic["value"], "login [redacted] failed")

    def test_hashes_do_not_depend_on_object_key_order(self):
        self.assertEqual(hashed({"a": 1, "b": 2}), hashed({"b": 2, "a": 1}))
        self.assertEqual(hashed({"b": 2, "a": 1}), {"sha256": digest({"a": 1, "b": 2})})

    def test_raw_upstream_release_is_excluded_and_platform_releases_are_deduplicated(self):
        release = {"terminology": "ncit", "identifier": "26.06e"}
        with captured() as stream, audited("lookup", {}, {}, ()) as record:
            record.result = {
                "nodes": [{"provenance": {"release": dict(release)}} for _ in range(3)],
                "raw": {"provenance": {"release": {"identifier": "upstream-canary"}}},
            }
        self.assertEqual(records(stream)[0]["release"]["resolved"], [release])
        self.assertNotIn("upstream-canary", stream.getvalue())

    def test_cancellation_propagates_and_discards_a_previously_set_result(self):
        with (
            captured() as stream,
            self.assertRaises(asyncio.CancelledError),
            audited("lookup", {}, {}, ()) as record,
        ):
            record.result = {"code": "C1"}
            raise asyncio.CancelledError()
        (result,) = records(stream)
        self.assertEqual(result["errorType"], "CancelledError")
        self.assertEqual(result["status"], "error")
        self.assertEqual(
            {key: result[key] for key in ("responseCode", "resultSize", "truncation")},
            {"responseCode": "internal_error", "resultSize": None, "truncation": None},
        )


class IndexActivationAuditTest(ServerFixture):
    def test_each_index_activation_logs_its_new_release_and_build_identity(self):
        with captured() as stream:
            for version in ("26.06e", "26.07a"):
                self.local_index.upsert_concepts(
                    normalized([concept("C1", version=version)]),
                    None,
                    self.context.embedding_provider,
                )
        first, second = records(stream, "index_activated")
        self.assertEqual((first["release"], second["release"]), ("26.06e", "26.07a"))
        self.assertNotEqual(first["build_id"], second["build_id"])
        self.assertEqual(self.context.index.get_active_manifest().release_version, "26.07a")


@patch("nci_sip_mcp.server.configure_logging")
class CrossDomainAuditPrivacyTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.context.ssis = FakeSSIS(self.settings)

    def test_all_cross_domain_parameters_keep_their_audit_privacy_class(self, _):
        calls = (
            (
                "find_data_elements_for_concept",
                {
                    "conceptCode": "bad",
                    "terminology": "ncit",
                    "release": "26.06e",
                    "expandDescendants": True,
                    "includePermissibleValues": True,
                    "limit": 17,
                    "cursor": "cursor-canary",
                },
                {"cursor"},
            ),
            (
                "get_concept_for_permissible_value",
                {
                    "permissibleValueId": "456",
                    "dataElementId": "123",
                    "value": "value-canary",
                    "release": "26.06e",
                    "version": "4.0",
                },
                {"value"},
            ),
            (
                "resolve_stored_value",
                {
                    "conceptCode": "bad",
                    "commons": "commons-canary",
                    "dataElementId": "123",
                    "release": "26.06e",
                },
                {"commons"},
            ),
            ("get_release_alignment", {"maxIntervalDays": -1}, set()),
        )
        for name, arguments, private in calls:
            with self.subTest(tool=name), captured() as stream:
                result = invoke(self.context, name, **arguments)
                self.assertEqual(result["error"]["code"], "invalid_request")
                expected = {
                    key: {"sha256": digest(value)} if key in private else value
                    for key, value in arguments.items()
                }
                self.assertEqual(records(stream)[0]["parameters"], expected)
                self.assertTrue(all(arguments[key] not in stream.getvalue() for key in private))
