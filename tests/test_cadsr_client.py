"""Offline caDSR fixtures crafted from the published JSON contracts.

See fixtures/cadsr/README.md for contract URLs. No fixture is a runtime data source.
"""

import base64
import itertools
import json
import socket
import ssl
import unittest
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from nci_sip_mcp.cadsr import CaDSRClient, export_state
from nci_sip_mcp.config import Settings
from nci_sip_mcp.errors import InputValidationError, PlatformError, correlated
from nci_sip_mcp.http_client import (
    UpstreamRejectedError,
    UpstreamTimeoutError,
    UpstreamTooLargeError,
    UpstreamUnavailableError,
)
from nci_sip_mcp.invocation import error_record
from nci_sip_mcp.release import RegistryMetadataError
from nci_sip_mcp.request_policy import Exchange, using_request_policy
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evs_client import http_error
from test_http_client import Reply, ScriptedPolicy, ServerTestCase

ROOT = Path(__file__).resolve().parents[1]
LISTING = '<pre><a href="releasedCDEsXML-OD.zip">download</a> 2026-07-01 22:19 116M\n</pre>'


def reply(body):
    return Reply(body=json.dumps(body).encode())


class ExportListingTest(unittest.TestCase):
    def test_recorded_listing_preserves_local_date_and_minute_precision(self):
        fixture = ROOT / "acceptance/fixtures/recorded/cadsr-ftp/cde-xml-listing.json"
        state = export_state(json.loads(fixture.read_text())["response"]["body"])
        self.assertEqual(
            state.to_dict(),
            {
                "published": False,
                "generatedAt": "2026-07-01T22:19",
                "sourceDistribution": "releasedCDEsXML-OD.zip",
            },
        )

    def test_layout_and_row_boundaries_keep_the_distribution_date(self):
        anchor = '<a href="releasedCDEsXML-OD.zip">file</a> 2026-07-01 22:19'
        for layout, listing in (
            (
                "reordered-pre",
                '<pre>116M  2026-07-01   22:19  <a href="releasedCDEsXML-OD.zip">x</a>\n</pre>',
            ),
            (
                "padded-table",
                (
                    "<table><tr>\n<td>2026-07-01 22:19</td><td>116M</td>\n"
                    '<td><a href="releasedCDEsXML-OD.zip">x</a></td></tr></table>'
                ),
            ),
            (
                "heading-before-table",
                "1999-01-01 01:01<table><tr><td>" + anchor + "</td></tr></table>",
            ),
            ("unterminated-pre", "<pre>" + anchor + "</pre>"),
            (
                "heading-after-table",
                "<table><tr>heading</tr></table>\n1999-01-01 01:01\n<pre>" + anchor + "</pre>",
            ),
        ):
            with self.subTest(layout=layout):
                self.assertEqual(export_state(listing).generated_at, "2026-07-01T22:19")

    def test_a_line_break_separates_the_distribution_from_the_date_of_another_file(self):
        readme = '<a href="README">README</a> 2024-01-22 12:01 395'
        archive = '<a href="releasedCDEsXML-OD.zip">file</a>'
        for separator in ("\n", "<br>", "<br/>"):
            with self.subTest(separator=separator):
                dated = f"<pre>{archive} 2026-07-01 22:19 116M{separator}{readme}</pre>"
                self.assertEqual(export_state(dated).generated_at, "2026-07-01T22:19")
                with self.assertRaises(RegistryMetadataError):
                    export_state(f"<pre>{archive} - 116M{separator}{readme}</pre>")

    def test_missing_duplicate_or_invalid_distribution_metadata_fails_closed(self):
        for listing in (
            LISTING.replace('href="releasedCDEsXML-OD.zip"', 'href="other.zip"'),
            LISTING + LISTING,
            LISTING.replace("2026-07-01", "2026-02-30"),
            LISTING.replace("2026-07-01 22:19", "unknown"),
            LISTING.replace("22:19", "22:19:40"),
            LISTING.replace("22:19", "22:19+04:00"),
            LISTING.replace("116M", "2026-07-02 02:19"),
            LISTING.replace("download", '<a href="releasedCDEsXML-OD.zip">again</a>'),
            LISTING.replace('href="released', 'href="old-released'),
            LISTING.replace("2026-07-01", "x2026-07-01"),
            LISTING.replace("2026-07-01 22:19", "2026-07-0122:19"),
        ):
            with self.subTest(listing=listing):
                with self.assertRaises(RegistryMetadataError) as raised:
                    export_state(listing)
                self.assertEqual(raised.exception.details, {"surface": "cadsr"})


class CaDSRClientTest(ServerTestCase):
    def cadsr(self, api, export=None, **options):
        settings = Settings(cadsr_base_url=api.url, cadsr_ftp_url=(export or api).url, **options)
        client = CaDSRClient(settings, user_agent=product_user_agent())
        client.http.sleep = lambda _: None
        client.match_http.sleep = lambda _: None
        return client

    def test_object_reads_preserve_payloads_and_exact_versioned_paths(self):
        for operation, key, path in (
            ("get_data_element", "DataElement", "/NCIAPI/1.0/api/DataElement/123"),
            ("get_form", "form", "/NCIFormAPI.v2_0:NciFormApiRad/Form/123"),
        ):
            with self.subTest(operation=operation):
                payload = {"publicId": "123", "version": "1.2"}
                server = self.serve(reply({key: payload, "apiResponse": {"type": "I"}}))
                result = getattr(self.cadsr(server), operation)("123", "1.2")
                self.assertEqual(result, payload)
                self.assertEqual(server.seen[0][0], path + "?version=1.2")

        with self.subTest(operation="unversioned data element"):
            server = self.serve(
                reply({"DataElement": {"publicId": "123"}, "registryRelease": "R1"})
            )
            self.assertEqual(self.cadsr(server).get_data_element("123"), {"publicId": "123"})

    def test_invalid_identifiers_and_versions_make_no_request(self):
        server = self.serve()
        client = self.cadsr(server)
        for operation in (client.get_data_element, client.get_form):
            for identifier, version in (
                ("0", None),
                ("1/2", None),
                ("123", "1&x=y"),
                ("123", "1.0a"),
            ):
                with (
                    self.subTest(
                        operation=operation.__name__, identifier=identifier, version=version
                    ),
                    self.assertRaises(InputValidationError),
                ):
                    operation(identifier, version)
        self.assertEqual(server.seen, [])

    def test_question_text_reaches_the_upstream_as_one_exact_parameter(self):
        text = "λ & key=value / quoted?"
        server = self.serve(reply({"DataElements": [{"publicId": "123"}]}))
        result = self.cadsr(server).get_by_question_text(text)

        self.assertEqual(result, [{"publicId": "123"}])
        self.assertEqual(
            parse_qs(urlsplit(server.seen[0][0]).query),
            {
                "documentText": [text],
                "documentType": ["Preferred Question Text"],
                "headerOnly": ["true"],
            },
        )

    def test_list_operations_keep_order_and_platform_fields(self):
        for operation, key, path, items in (
            (
                CaDSRClient.list_contexts,
                "contextNames",
                "/NCILovAPI/1.0/api/v1/context_names",
                ["B", "A"],
            ),
            (
                CaDSRClient.get_crdc_list,
                "CRDCDataElements",
                "/NCIAPI/1.0/api/DataElements/getCRDCList",
                [{"CDE Public ID": "123"}],
            ),
        ):
            with self.subTest(operation=operation):
                server = self.serve(reply({key: items}))
                self.assertEqual(operation(self.cadsr(server)), items)
                self.assertEqual(server.seen[0][0], path)

    def test_object_reads_distinguish_absence_from_malformed_envelopes(self):
        for body in (
            [],
            {},
            {"DataElement": []},
            {"DataElement": None},
            {"DataElement": None, "apiResponse": []},
        ):
            with self.subTest(body=body):
                server = self.serve(reply(body))
                with self.assertRaises(PlatformError) as raised:
                    self.cadsr(server).get_data_element("123")
                self.assertEqual(raised.exception.code, "upstream_unavailable")

        with self.subTest(envelope="informational data element null"):
            server = self.serve(reply({"DataElement": None, "apiResponse": {"type": "I"}}))
            self.assertIsNone(self.cadsr(server).get_data_element("123"))

        with self.subTest(envelope="error form null"):
            server = self.serve(
                reply({"form": None, "apiResponse": {"type": "E", "message": "No data"}})
            )
            with self.assertRaises(PlatformError) as raised:
                self.cadsr(server).get_form("123")
            self.assertEqual(raised.exception.code, "not_found")
            self.assertEqual(len(server.seen), 1)

        with self.subTest(envelope="bare form null followed by informational form null"):
            server = self.serve(
                reply({"form": None}), reply({"form": None, "apiResponse": {"type": "I"}})
            )
            client = self.cadsr(server)
            with self.assertRaises(PlatformError) as raised:
                client.get_form("123")
            self.assertEqual(raised.exception.code, "upstream_unavailable")
            self.assertIsNone(client.get_form("123"))

    def test_malformed_lists_are_errors_but_empty_lists_are_valid(self):
        for value in (None, {}, [1]):
            with self.subTest(value=value):
                server = self.serve(reply({"contextNames": value}))
                with self.assertRaises(PlatformError):
                    self.cadsr(server).list_contexts()
        server = self.serve(reply({"contextNames": []}))
        self.assertEqual(self.cadsr(server).list_contexts(), [])

    def test_match_sends_one_object_and_value_matching_sends_the_contract_array(self):
        cde = {"entity": "Fixture", "numberOfMatches": 0, "numberofPVs": 0, "sequenceNumber": 1}
        server = self.serve(reply({"matchResults": cde}), reply({"matchResults": []}))
        client = self.cadsr(server)
        entity = {"entity": "Fixture", "entityUserTip": "A & B", "pvvmData": [{"name": "X"}]}
        self.assertEqual(client.match_data_element(entity, {"matchLimit": "3"}), cde)
        self.assertEqual(
            client.match_value_meanings(
                [{"name": "X"}], {"matchType": "Restricted", "function": "match"}
            ),
            [],
        )
        self.assertEqual([json.loads(body) for body in server.bodies], [entity, [{"name": "X"}]])
        self.assertEqual(server.seen[0][1]["matchlimit"], "3")
        self.assertEqual(server.seen[1][1]["matchtype"], "Restricted")
        self.assertEqual(server.seen[1][1]["function"], "match")
        self.assertEqual(
            [path for path, _ in server.seen],
            [
                "/NCIAPI.v2_0.cdeMatch.api:cdeMatch_rad/cdeMatch",
                "/vmMatch/v1/vmMatch",
            ],
        )

    def test_missing_match_object_is_not_an_empty_success(self):
        server = self.serve(reply({"matchResults": None, "apiResponse": {"type": "I"}}))
        with self.assertRaises(PlatformError) as raised:
            self.cadsr(server).match_data_element({"entity": "Fixture"}, {})
        self.assertEqual(raised.exception.code, "upstream_unavailable")

    def test_matching_uses_its_configured_timeout_for_one_post(self):
        client = self.cadsr(self.serve(), match_timeout_seconds=45)
        observed = []

        def timeout(request, seconds):
            observed.append(
                (request.get_method(), request.get_header("Content-type"), request.data, seconds)
            )
            raise TimeoutError

        with (
            patch("nci_sip_mcp.http_client._open", side_effect=timeout),
            self.assertRaises(UpstreamTimeoutError) as raised,
        ):
            client.match_data_element({"entity": "Fixture"}, {})
        self.assertEqual(observed, [("POST", "application/json", b'{"entity": "Fixture"}', 45)])
        self.assertEqual(
            raised.exception.details, {"surface": "cadsr", "seconds": 45, "attempts": 1}
        )

    def test_data_element_retry_waits_out_the_pause_before_returning_content(self):
        server = self.serve(Reply(503), reply({"DataElement": {"publicId": "123"}}))
        client = self.cadsr(server)
        waits = []
        client.http.sleep = waits.append
        self.enterContext(patch("nci_sip_mcp.bounds.monotonic", lambda: sum(waits)))

        with patch.object(client.http, "jitter", side_effect=lambda low, high: high):
            data_element = client.get_data_element("123")

        self.assertEqual(data_element, {"publicId": "123"})
        self.assertEqual(waits, [2.0])

    def test_export_origin_gets_no_authorization_even_with_a_configured_credential(self):
        credential = "fixture:" + uuid4().hex
        api = self.serve()
        export = self.serve(Reply(body=LISTING.encode()))
        result = self.cadsr(api, export, cadsr_credential=credential).resolve_registry_release()
        self.assertEqual(result.generated_at, "2026-07-01T22:19")
        self.assertEqual(api.seen, [])
        self.assertNotIn("authorization", export.seen[0][1])
        self.assertEqual(export.seen[0][0], "/CDE/XML/")

    def test_401_is_not_retried_or_hidden_when_no_credential_exists(self):
        server = self.serve(Reply(401))
        with self.assertRaises(UpstreamRejectedError) as raised:
            self.cadsr(server).list_contexts()
        self.assertEqual(raised.exception.details["status"], 401)
        self.assertEqual(len(server.seen), 1)
        self.assertNotIn("authorization", server.seen[0][1])

    def test_auth_echoes_are_redacted_in_every_representation(self):
        credential = "fixture:" + uuid4().hex
        token = base64.b64encode(credential.encode()).decode()
        message = " ".join((credential, credential.split(":")[1], token, "Basic " + token))
        server = self.serve(Reply(401, reason=message))
        client = self.cadsr(server, cadsr_credential=credential)
        with (
            self.assertLogs("nci_sip_mcp", level="DEBUG") as logs,
            self.assertRaises(UpstreamRejectedError) as raised,
        ):
            client.list_contexts()
        output = repr((str(raised.exception), raised.exception.details, logs.output))
        for secret in (credential, credential.split(":")[1], token):
            self.assertNotIn(secret, output)
        self.assertEqual(
            str(raised.exception),
            "CADSR request failed for /NCILovAPI/1.0/api/v1/context_names: HTTP 401 Unauthorized",
        )


class ClientBoundaryTest(ServerTestCase):
    def test_export_withholds_password_retry_advice_without_sending_authorization(self):
        echoed_digits = "87654321"
        genuine = "87654322"
        for advice, guidance in (
            (echoed_digits, {"withheld": ["retryAfter"]}),
            (genuine, {"retryAfter": genuine}),
        ):
            with self.subTest(advice=advice):
                unavailable = Reply(503, headers={"Retry-After": advice})
                server = self.serve(unavailable, unavailable)
                client = self.cadsr(server, cadsr_credential=f"fixture:{echoed_digits}")
                waits = []
                client.export_http.sleep = waits.append
                with (
                    patch("nci_sip_mcp.bounds.monotonic", lambda waits=waits: sum(waits)),
                    self.assertRaises(UpstreamUnavailableError) as raised,
                ):
                    client.resolve_registry_release()
                self.assertTrue(server.seen)
                for path, headers in server.seen:
                    self.assertEqual(path, "/CDE/XML/")
                    self.assertNotIn("authorization", headers)
                self.assertEqual(raised.exception.details["status"], 503)
                self.assertEqual(
                    {
                        key: value
                        for key, value in raised.exception.details.items()
                        if key in {"withheld", "retryAfter"}
                    },
                    guidance,
                )

    def test_export_client_errors_are_not_a_registry_state(self):
        for status in (400, 401, 403, 404):
            with self.subTest(status=status):
                server = self.serve(Reply(status, body=b""), Reply(body=LISTING.encode()))
                with self.assertRaises(UpstreamRejectedError) as raised:
                    self.cadsr(server).resolve_registry_release()
                self.assertEqual(raised.exception.details["status"], status)
                self.assertEqual(len(server.seen), 1)

    def test_unreadable_404_body_is_still_an_export_failure(self):
        client = self.cadsr(self.serve())
        for failure in (OSError("unreadable"), HTTPException("incomplete")):
            error = http_error(404)
            with (
                self.subTest(failure=type(failure).__name__),
                patch.object(error, "read", side_effect=failure),
                patch("nci_sip_mcp.http_client._open", side_effect=error) as opened,
                self.assertRaises(UpstreamRejectedError) as raised,
            ):
                client.resolve_registry_release()
            self.assertEqual(raised.exception.details["status"], 404)
            self.assertEqual(opened.call_count, 1)

    def cadsr(self, server, **options):
        client = CaDSRClient(
            Settings(cadsr_base_url=server.url, cadsr_ftp_url=server.url, **options),
            user_agent=product_user_agent(),
        )
        for http in (client.http, client.match_http, client.export_http):
            http.sleep = lambda _: None
        return client

    def test_both_matching_operations_send_the_configured_authorization(self):
        credential = "fixture:" + uuid4().hex
        server = self.serve(reply({"matchResults": {}}), reply({"matchResults": []}))
        client = self.cadsr(server, cadsr_credential=credential)
        self.assertEqual(client.match_data_element({"entity": "X"}, {}), {})
        self.assertEqual(client.match_value_meanings([{"name": "X"}], {}), [])
        expected = "Basic " + base64.b64encode(credential.encode()).decode()
        self.assertEqual(
            [headers.get("authorization") for _, headers in server.seen], [expected] * 2
        )

    def test_matching_redacts_echoed_raw_credentials_and_passwords(self):
        credential = "fixture:" + uuid4().hex
        token = base64.b64encode(credential.encode()).decode()
        secrets = (credential, credential.split(":")[1], token)
        server = self.serve(Reply(401, reason=" ".join(secrets)))
        client = self.cadsr(server, cadsr_credential=credential)
        with (
            self.assertLogs("nci_sip_mcp", level="DEBUG") as logs,
            self.assertRaises(UpstreamRejectedError) as raised,
        ):
            client.match_value_meanings([{"name": "X"}], {})
        output = repr((str(raised.exception), raised.exception.details, logs.output))
        for secret in secrets:
            self.assertNotIn(secret, output)
        self.assertEqual(
            str(raised.exception),
            "CADSR request failed for /vmMatch/v1/vmMatch: HTTP 401 Unauthorized",
        )

    def test_value_matching_and_exports_use_their_configured_timeouts(self):
        client = self.cadsr(self.serve(), timeout_seconds=17, match_timeout_seconds=43)
        for operation, seconds, attempts in (
            (lambda: client.match_value_meanings([{"name": "X"}], {}), 43, 1),
            (lambda: client.export_http.get_text("/CDE/XML/"), 17, 2),
        ):
            observed = []

            def timeout(request, timeout_seconds, observed=observed):
                observed.append(timeout_seconds)
                raise TimeoutError

            with (
                patch("nci_sip_mcp.http_client._open", side_effect=timeout),
                self.assertRaises(UpstreamTimeoutError) as raised,
            ):
                operation()
            self.assertEqual(observed, [seconds] * attempts)
            self.assertEqual(
                raised.exception.details,
                {"surface": "cadsr", "seconds": seconds, "attempts": attempts},
            )

    def test_all_cadsr_transports_enforce_the_ten_mib_response_bound(self):
        limit = 10 * 1024 * 1024
        for name in ("http", "match_http", "export_http"):
            server = self.serve(Reply(declared_length=limit + 1))
            transport = getattr(self.cadsr(server), name)
            with self.subTest(name=name), self.assertRaises(UpstreamTooLargeError) as raised:
                transport.get_json("/oversized")
            self.assertEqual(
                raised.exception.details,
                {"bound": "cadsr_response_bytes", "limit": limit, "reached": limit + 1},
            )
            self.assertEqual(len(server.seen), 1)

    def test_non_utf8_form_reaches_the_common_parser_and_text_names_its_surface(self):
        server = self.serve(Reply(body=b"\xff"), Reply(body=b"\xff"))
        client = self.cadsr(server)
        with self.assertRaises(PlatformError) as form:
            client.get_form("123")
        self.assertEqual(form.exception.code, "upstream_unavailable")
        with self.assertRaises(UpstreamUnavailableError) as text:
            client.export_http.get_text("/CDE/XML/")
        self.assertEqual(text.exception.details, {"surface": "cadsr", "attempts": 1})
        self.assertIn("not UTF-8", str(text.exception))


STAGING = "https://cadsrapi-stage.cancer.gov"
PRODUCTION = "https://cadsrapi.cancer.gov"
HINT = "check the NIH VPN for caDSR staging"
CREDENTIAL = "reader:synthetic-secret-1"


def dns_failure():
    return socket.gaierror(socket.EAI_NONAME, "synthetic-resolver-detail")


def wrapped_dns_failure():
    return URLError(dns_failure())


class AnyTargetPolicy(ScriptedPolicy):
    """Scripted outcomes for whatever origin the client was configured with; nothing is sent."""

    @contextmanager
    def request(self, request):
        self.selected = request
        yield self


class StagingHintTest(unittest.TestCase):
    """The hint is the server's own wording for one case: the staging origin, DNS failure."""

    def run_call(self, base, outcomes, *, export=False, matching=False, **options):
        policy = AnyTargetPolicy("", outcomes)
        with using_request_policy(policy):
            client = CaDSRClient(
                Settings(cadsr_base_url=base + "/rad", cadsr_ftp_url=base + "/ftp", **options),
                user_agent=product_user_agent(),
            )
        for http in (client.http, client.match_http, client.export_http):
            http.sleep = lambda _: None
        with self.assertRaises(Exception) as raised:
            if export:
                client.export_http.get_text("/x")
            elif matching:
                client.match_data_element({"entity": "Fixture"}, {})
            else:
                client.list_contexts()
        with correlated():
            return error_record(raised.exception)["error"], policy

    def test_staging_dns_failure_suggests_checking_the_vpn_and_keeps_its_contract(self):
        for base, failure, matching in itertools.product(
            (STAGING, "HTTPS://CadsrAPI-Stage.cancer.gov:443"),
            (dns_failure, wrapped_dns_failure),
            (False, True),
        ):
            with self.subTest(base=base, failure=failure.__name__, matching=matching):
                attempts = 1 if matching else 2
                error, policy = self.run_call(
                    base,
                    [failure() for _ in range(attempts)],
                    matching=matching,
                    cadsr_credential=CREDENTIAL,
                )
                self.assertEqual(error["code"], "upstream_unavailable")
                self.assertEqual(error["details"], {"surface": "cadsr", "attempts": attempts})
                self.assertIn(HINT, error["message"])
                self.assertNotIn("synthetic-resolver-detail", error["message"])
                self.assertNotIn(CREDENTIAL.partition(":")[2], str(error))
                self.assertEqual(len(policy.entries), attempts)

    def test_the_hint_names_a_check_and_never_a_cause(self):
        error, _ = self.run_call(STAGING, [dns_failure()] * 2)
        self.assertIn("did not resolve; " + HINT, error["message"])
        self.assertEqual(
            error["message"],
            "CADSR request failed for /NCILovAPI/1.0/api/v1/context_names: transport failure. "
            "The host name did not resolve; " + HINT + ". Retry later.",
        )

    def test_no_other_target_or_failure_gets_the_hint(self):
        reset = ConnectionResetError("reset")
        for name, base, outcomes, code, attempts in (
            ("production", PRODUCTION, [dns_failure()] * 2, "upstream_unavailable", 2),
            ("loopback", "http://127.0.0.1:8765", [dns_failure()] * 2, "upstream_unavailable", 2),
            (
                "custom host",
                "https://cadsr.example.test",
                [dns_failure()] * 2,
                "upstream_unavailable",
                2,
            ),
            ("lookalike", STAGING + ".evil.test", [dns_failure()] * 2, "upstream_unavailable", 2),
            ("other port", STAGING + ":8443", [dns_failure()] * 2, "upstream_unavailable", 2),
            (
                "plain http",
                "http://cadsrapi-stage.cancer.gov",
                [dns_failure()] * 2,
                "upstream_unavailable",
                2,
            ),
            ("refused", STAGING, [ConnectionRefusedError("no")] * 2, "upstream_unavailable", 2),
            (
                "earlier dns",
                STAGING,
                [dns_failure(), reset],
                "upstream_unavailable",
                2,
            ),
            ("timeout", STAGING, [TimeoutError("slow")] * 2, "timeout", 2),
            (
                "tls",
                STAGING,
                [URLError(ssl.SSLCertVerificationError("synthetic"))],
                "upstream_unavailable",
                1,
            ),
        ):
            with self.subTest(name):
                error, _ = self.run_call(base, outcomes)
                self.assertEqual(error["code"], code)
                self.assertEqual(error["details"]["attempts"], attempts)
                self.assertNotIn("VPN", error["message"])
                if name == "production":
                    self.assertEqual(
                        error["message"],
                        "CADSR request failed for /NCILovAPI/1.0/api/v1/context_names: "
                        "transport failure. Retry later.",
                    )

    def test_staging_401_is_rejected_without_the_hint(self):
        reply = Exchange(401, {}, b'{"message":"Unauthorized"}')
        error, policy = self.run_call(STAGING, [reply])
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertEqual(error["details"]["status"], 401)
        self.assertNotIn("VPN", error["message"])
        self.assertEqual(urlsplit(policy.selected.full_url).hostname, "cadsrapi-stage.cancer.gov")

    def test_the_export_host_never_gets_the_hint(self):
        error, _ = self.run_call(STAGING, [dns_failure()] * 2, export=True)
        self.assertEqual(error["details"], {"surface": "cadsr", "attempts": 2})
        self.assertNotIn("VPN", error["message"])
        self.assertEqual(
            error["message"], "CADSR request failed for /x: transport failure. Retry later."
        )

    def test_a_base_url_with_user_info_is_rejected_before_any_request(self):
        with self.assertRaises(ValueError):
            Settings(cadsr_base_url="https://cadsrapi-stage.cancer.gov@evil.test/rad")
