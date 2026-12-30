"""All callers of a server share one limit on the starts to each upstream API (#1481)."""

import asyncio
import json
import re
from threading import Barrier, Thread
from unittest.mock import patch
from urllib.error import URLError

from api_limits import (
    GOVERNED,
    PILOT_RATES,
    RATE_SETTINGS,
    LimitedApiTestCase,
    failing,
    in_session,
    open_session,
    refused,
    serving,
)

from fakes import captured, records
from nci_sip_mcp.api_starts import ApiLimits, ApiStarts
from nci_sip_mcp.bounds import Budget, budgeted, deadline_scope
from nci_sip_mcp.cadsr import CaDSRClient
from nci_sip_mcp.context import Context
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.http_client import UpstreamError
from nci_sip_mcp.invocation import call
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.request_policy import Exchange, using_request_policy
from nci_sip_mcp.server import create_mcp
from nci_sip_mcp.ssis import SSISClient
from nci_sip_mcp.transport import create_http_app

# One start each: a tool of each API.
ONE_START = {
    "evs": ("get_concept", {"terminology": "ncit", "code": "C1", "release": "26.06e"}),
    "cadsr": ("get_data_element", {"publicId": "123"}),
    "ssis": ("find_data_elements_for_concept", {"conceptCode": "C1"}),
}
# Several starts one after the other: among them the start concept and four levels below it.
WALKS = {
    "get_concept_neighborhood": {"kinds": ["child"], "depth": 4},
    "get_concept_hierarchy": {"direction": "child", "depth": 4},
}


class StartLimitTest(LimitedApiTestCase):
    def walk(self, tool):
        return self.tool(tool, terminology="ncit", code="C1", release="26.06e", **WALKS[tool])

    def test_each_api_has_its_own_limit_in_every_second(self):
        rates = {"evs": 4, "cadsr": 2, "ssis": 1}
        self.restarted(rates)
        now = self.start_recording()
        # Nothing has used an API before its turn, so its first calls start without a wait.
        for api, rate in rates.items():
            with self.subTest(api):
                since = self.clock.now
                for _ in range(rate + 1):
                    name, arguments = ONE_START[api]
                    self.tool(name, **arguments)
                self.assertEqual(self.wire.offsets(since, api), [0] * rate + [1])
        self.assertEqual(self.clock.now - now, 3)

    def test_an_api_without_a_setting_is_not_limited(self):
        self.restarted({"evs": 1})
        now = self.start_recording()
        name, arguments = ONE_START["cadsr"]
        for _ in range(12):
            self.tool(name, **arguments)
        for _ in range(2):
            self.concept()
        self.assertEqual(self.wire.offsets(now, "cadsr"), [0] * 12)
        self.assertEqual(self.wire.offsets(now, "evs"), [0, 1])

    def test_retries_and_failed_connections_count_as_starts(self):
        self.restarted(PILOT_RATES)
        now = self.start_recording()
        self.wire.script += [refused(500), self.answered, failing(URLError("refused"))]
        for _ in range(3):
            failed, _answer = self.concept()
            self.assertFalse(failed)
        self.assertEqual(self.wire.offsets(now), [0, 0, 0, 0, 1])

    @staticmethod
    def answered():
        """No answer of its own: the API's usual content."""

    def test_tools_resources_and_both_evs_services_share_the_limit(self):
        self.restarted(PILOT_RATES)
        now = self.start_recording()
        self.concept()
        self.session(lambda client: client.read_resource("ncit://concept/26.06e/C1"))
        invoke(self.context, "get_concept", "ncit", "C1", release="26.06e")
        self.context.fhir.get_json("/metadata")
        self.concept()
        self.assertEqual(self.wire.offsets(now), [0, 0, 0, 0, 1])

    def test_a_supplied_evs_client_shares_its_limit_with_fhir(self):
        settings = self.configured()
        evs = EVSClient(settings.evs_base_url, starts=ApiStarts(1), user_agent="test")
        context = Context(settings, evs=evs)
        for client in (context.evs.http, context.fhir):
            client.sleep = self.clock.sleep
        now = self.clock.now
        context.evs.http.get_json("/x")
        context.fhir.get_json("/x")
        self.assertEqual(self.wire.offsets(now), [0, 1])

    def test_two_principals_share_the_limit(self):
        self.restarted(PILOT_RATES, **GOVERNED)
        now = self.start_recording()
        name, arguments = ONE_START["evs"]

        async def scenario():
            async with serving(self.settings, self.context) as client:
                for token in ("ada/lab/desk/1", "bob/lab/desk/1"):
                    opened = await open_session(client, token)
                    for _ in range(3):
                        answer = await in_session(
                            client, opened, token, "tools/call", name=name, arguments=arguments
                        )
                        self.assertEqual(answer.status_code, 200)
                        self.assertFalse(answer.json()["result"].get("isError", False))

        asyncio.run(scenario())
        self.assertEqual(self.wire.offsets(now), [0, 0, 0, 0, 1, 1])

    def test_callers_at_the_same_moment_cannot_pass_the_limit_together(self):
        self.restarted(PILOT_RATES)
        now = self.start_recording()
        together, answers = Barrier(12), []

        def caller():
            together.wait(10)
            # The next free place is a second away, so nobody waits and the clock stands still.
            with deadline_scope(0.5):
                answers.append(call("read", lambda: self.context.evs.http.get_json("/x")))

        threads = [Thread(target=caller) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(self.wire.offsets(now), [0] * 4)
        codes = [answer["error"]["code"] for answer in answers if "error" in answer]
        self.assertEqual(codes, ["bound_exceeded"] * 8)

    def test_a_call_waits_inside_its_deadline_and_still_answers_in_full(self):
        for tool in WALKS:
            with self.subTest(tool):
                self.restarted()
                self.wire.starts.clear()
                unlimited = self.walk(tool)
                count = len(self.wire.starts)
                self.restarted({"evs": 1})
                now = self.start_recording()
                limited = self.walk(tool)
                self.assertFalse(limited[0])
                self.assertEqual(self.stable(limited[1]), self.stable(unlimited[1]))
                self.assertGreaterEqual(count, 5)
                self.assertEqual(self.wire.offsets(now), list(range(count)))

    @staticmethod
    def stable(answer):
        """The answer without what differs in every call."""
        return re.sub(r'"(retrievedAt|correlationId)": "[^"]+"', "", json.dumps(answer))

    def test_after_a_wait_the_transport_timeout_fits_what_is_left_of_the_deadline(self):
        self.restarted({"evs": 1}, NCI_SIP_CALL_DEADLINE_SECONDS="10")
        self.start_recording()
        self.walk("get_concept_hierarchy")
        self.assertEqual([start.timeout for start in self.wire.starts], [10, 9, 8, 7, 6])

    def test_a_wait_beyond_the_deadline_is_an_error_and_never_a_partial_graph(self):
        for tool in WALKS:
            with self.subTest(tool):
                self.restarted({"evs": 1}, NCI_SIP_CALL_DEADLINE_SECONDS="2.5")
                now = self.start_recording()
                failed, answer = self.walk(tool)
                self.assertTrue(failed, answer)
                self.assertEqual(answer.keys(), {"error"})
                error = answer["error"]
                self.assertEqual(error["code"], "bound_exceeded")
                details = error["details"]
                self.assertEqual((details["bound"], details["limit"]), ("deadline", 2500))
                self.assertIn(details["reached"], range(2000, 2501))
                # The refused start used no place: the next caller gets the next second.
                self.concept()
                self.assertEqual(self.wire.offsets(now), [0, 1, 2, 3])

    def test_a_local_refusal_uses_no_place(self):
        self.restarted({"evs": 1})
        now = self.start_recording()
        with budgeted(Budget(requests=0)):
            refusal = call("read", lambda: self.context.evs.http.get_json("/x"))
        self.assertEqual(refusal["error"]["details"]["bound"], "requests")
        self.concept()
        self.concept()
        self.assertEqual(self.wire.offsets(now), [0, 1])

    def test_starts_age_out_individually_and_diagnostics_measure_only_the_wait(self):
        self.restarted({"evs": 2})
        now = self.start_recording()
        read = self.context.evs.http.get_json
        self.clock.advance(0.75)
        read("/first")
        self.clock.advance(0.5)
        read("/second")
        with captured() as logs:
            read("/third")
            read("/fourth")
        self.assertEqual(self.wire.offsets(now), [0.75, 1.25, 1.75, 2.25])
        self.assertEqual(
            [row["apiWaitMs"] for row in records(logs, "upstream_request")], [500, 500]
        )

    def test_an_index_command_waits_as_long_as_it_needs(self):
        self.restarted({"evs": 1}, NCI_SIP_CALL_DEADLINE_SECONDS="2", NCI_SIP_INDEX_BATCH_SIZE="1")
        now = self.start_recording()
        built = invoke(self.context, "index_codes", ["C1", "C2", "C3", "C4"])
        self.assertNotIn("error", built)
        # The release and four batches, past the deadline that a call would have.
        self.assertEqual(self.wire.offsets(now), [0, 1, 2, 3, 4])

    def test_a_controlled_request_learns_that_the_limit_refused_it_before_entry(self):
        class Controlled:
            witnesses: tuple[bool, ...] = ()

            def request(self, _request):
                return self

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def check_wait(self, _seconds):
                return None

            def exchange(self, *, on_start, **_):
                try:
                    return on_start.invoke(
                        admit=lambda: None, operation=lambda: Exchange(200, {}, b'{"ok": true}')
                    )
                finally:
                    self.witnesses += (on_start.refused_before_entry,)

        policy = Controlled()
        with using_request_policy(policy):
            self.restarted({"evs": 1})
        self.start_recording()
        policy.witnesses = ()
        read = self.context.evs.http.get_json
        self.assertEqual(read("/x"), {"ok": True})
        with deadline_scope(0.5):
            refusal = call("read", lambda: read("/x"))
        self.assertEqual(refusal.get("error", {}).get("code"), "bound_exceeded")
        self.assertEqual(policy.witnesses, (False, True))


class PauseAtTheBoundaryTest(LimitedApiTestCase):
    def test_a_caller_during_a_long_pause_gets_an_error_not_an_empty_answer(self):
        self.start_recording()
        self.wire.script.append(refused(503, "60"))
        with self.assertRaises(UpstreamError):
            self.context.cadsr.match_http.post_json("/x", {})
        self.wire.starts.clear()
        self.clock.advance(1.75)  # The remaining 58.25 seconds round up, not to nearest.
        name, arguments = ONE_START["cadsr"]
        failed, answer = self.tool(name, **arguments)
        self.assertTrue(failed, answer)
        self.assertEqual(answer["error"]["code"], "upstream_unavailable")
        self.assertEqual(
            answer["error"]["message"],
            "CADSR paused after overload. Retry after 59 seconds.",
        )
        self.assertEqual(answer["error"]["details"], {"surface": "cadsr", "retryAfter": "59"})
        self.assertEqual(self.wire.starts, [])


class StartLimitSettingsTest(LimitedApiTestCase):
    def test_a_rate_is_a_positive_whole_number_or_unset(self):
        for api, variable in RATE_SETTINGS.items():
            field = variable.removeprefix("NCI_SIP_").lower()
            with self.subTest(variable, value="unset"):
                self.assertIsNone(getattr(self.configured(), field, "no such setting"))
            with self.subTest(variable, value="7"):
                self.assertEqual(getattr(self.configured({api: 7}), field, None), 7)
            for value in ("0", "-1", "4.5", "nan", "fast", ""):
                with (
                    self.subTest(variable, value=value),
                    self.assertRaisesRegex(ValueError, rf"\b{variable}\b"),
                ):
                    self.configured({api: value})

    def test_governed_http_needs_all_three_rates_and_names_the_missing_one(self):
        def start(rates):
            create_http_app(self.configured(rates, **GOVERNED), context=self.restarted(rates))

        start(PILOT_RATES)
        for api, variable in RATE_SETTINGS.items():
            rates = {name: rate for name, rate in PILOT_RATES.items() if name != api}
            with self.subTest(variable), self.assertRaisesRegex(ValueError, rf"\b{variable}\b"):
                start(rates)

    def test_governed_http_refuses_clients_that_do_not_use_its_rates(self):
        settings = self.configured(PILOT_RATES, **GOVERNED)
        served = {
            f"{api}, {case}": (variable, Context(self.configured(rates)))
            for api, variable in RATE_SETTINGS.items()
            for case, rates in (
                ("no limit", {name: 4 for name in PILOT_RATES if name != api}),
                ("another rate", PILOT_RATES | {api: 5}),
            )
        }
        for case, (variable, context) in served.items():
            with self.subTest(case), self.assertRaisesRegex(ValueError, rf"\b{variable}\b"):
                create_http_app(settings, context=context)

    def test_governed_http_names_the_limit_a_supplied_context_does_not_use(self):
        context = Context(self.configured(PILOT_RATES))
        for variable in (
            "NCI_SIP_API_MAX_CONCURRENT_CALLS",
            "NCI_SIP_API_MIN_PAUSE_SECONDS",
            "NCI_SIP_API_MAX_PAUSE_SECONDS",
        ):
            settings = self.configured(PILOT_RATES, **GOVERNED, **{variable: "5"})
            with self.subTest(variable), self.assertRaisesRegex(ValueError, rf"\b{variable}\b"):
                create_http_app(settings, context=context)

    def test_default_built_clients_start_without_limit_settings(self):
        self.context = Context(
            self.settings,
            evs=EVSClient(self.settings.evs_base_url, user_agent="test"),
            cadsr=CaDSRClient(self.settings, user_agent="test"),
            ssis=SSISClient(self.settings, user_agent="test"),
        )
        self.assertTrue(self.session(lambda client: client.list_tools()).tools)
        # Replacing EVS leaves FHIR on a separate allowance with the same default limits.
        self.context.evs = EVSClient(self.settings.evs_base_url, user_agent="test")
        self.assertTrue(self.session(lambda client: client.list_tools()).tools)

    def test_supplied_clients_must_observe_default_limits_even_without_start_rates(self):
        evs = EVSClient(
            self.settings.evs_base_url,
            starts=ApiStarts(None, ApiLimits(max_calls=12, min_pause=1)),
            user_agent="test",
        )
        cadsr = CaDSRClient(self.configured(NCI_SIP_API_MIN_PAUSE_SECONDS="1"), user_agent="test")
        ssis = SSISClient(self.configured(NCI_SIP_API_MAX_PAUSE_SECONDS="300"), user_agent="test")
        for variable, supplied in (
            ("NCI_SIP_API_MAX_CONCURRENT_CALLS", {"evs": evs}),
            ("NCI_SIP_API_MIN_PAUSE_SECONDS", {"cadsr": cadsr}),
            ("NCI_SIP_API_MAX_PAUSE_SECONDS", {"ssis": ssis}),
        ):
            with self.subTest(variable), self.assertRaisesRegex(ValueError, rf"\b{variable}\b"):
                Context(self.settings, **supplied)

    def test_trusted_local_adapters_refuse_a_context_with_different_api_limits(self):
        for transport, start in (("stdio", create_mcp), ("streamable-http", create_http_app)):
            settings = self.configured(
                NCI_SIP_TRANSPORT=transport, NCI_SIP_API_MAX_CONCURRENT_CALLS="2"
            )
            with (
                self.subTest(transport),
                self.assertRaisesRegex(ValueError, r"\bNCI_SIP_API_MAX_CONCURRENT_CALLS\b"),
            ):
                start(settings, context=self.context)

    def test_a_replaced_export_client_must_still_use_the_default_pause_limit(self):
        other = CaDSRClient(self.configured(NCI_SIP_API_MAX_PAUSE_SECONDS="300"), user_agent="test")
        self.context.cadsr.export_http = other.export_http
        with self.assertRaisesRegex(ValueError, r"\bNCI_SIP_API_MAX_PAUSE_SECONDS\b"):
            create_mcp(self.settings, context=self.context)

    def test_a_supplied_client_cannot_bypass_a_configured_rate(self):
        settings = self.configured({"evs": 4})
        for rate in (None, 5):
            evs = EVSClient(settings.evs_base_url, starts=ApiStarts(rate), user_agent="test")
            with self.subTest(rate=rate), self.assertRaisesRegex(ValueError, RATE_SETTINGS["evs"]):
                Context(settings, evs=evs)

    def test_an_unset_rate_does_not_stop_checking_the_rates_that_are_set(self):
        cadsr = CaDSRClient(self.configured({"cadsr": 5}), user_agent="test")
        with self.assertRaisesRegex(ValueError, RATE_SETTINGS["cadsr"]):
            Context(self.configured({"cadsr": 4}), cadsr=cadsr)

    def test_governed_http_refuses_separate_allowances_even_at_the_same_rate(self):
        settings = self.configured(PILOT_RATES, **GOVERNED)
        context = Context(settings)
        for api, client in (
            ("evs", context.fhir),
            ("cadsr", context.cadsr.match_http),
            ("cadsr", context.cadsr.export_http),
        ):
            with (
                self.subTest(client.base_url),
                patch.object(client, "starts", ApiStarts(PILOT_RATES[api])),
                self.assertRaisesRegex(ValueError, RATE_SETTINGS[api]),
            ):
                create_http_app(settings, context=context)
