"""After 429, 503 or 504 an upstream API rests for every caller of the server (#1482)."""

from datetime import UTC, datetime
from http import HTTPStatus
from http.client import HTTPException
from unittest.mock import patch
from urllib.error import URLError

from api_limits import (
    PILOT_RATES,
    LimitedApiTestCase,
    SlowBody,
    failing,
    refused,
)

from fakes import captured, records
from nci_sip_mcp.bounds import Budget, budgeted, deadline_scope
from nci_sip_mcp.http_client import UpstreamError
from nci_sip_mcp.invocation import call
from nci_sip_mcp.request_policy import Exchange, using_request_policy

ONCE = {"NCI_SIP_EVS_MAX_ATTEMPTS": "1"}
EVS_HTTPS_ONCE = {
    **ONCE,
    "NCI_SIP_EVS_BASE_URL": "https://evs.invalid",
    "NCI_SIP_EVS_FHIR_BASE_URL": "https://fhir.evs.invalid",
}


class ControlledRequests:
    """A request policy that declares each start and lets `answer` give the exchange."""

    def __init__(self, answer):
        self.answer = answer

    def request(self, _request):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def check_wait(self, _seconds):
        return None

    def exchange(self, *, on_start, **_):
        on_start()
        return self.answer(on_start)


class PausedApiTestCase(LimitedApiTestCase):
    def setUp(self):
        super().setUp()
        self.restarted(**ONCE)

    def fail_once(self, answer, send=None):
        self.wire.script.append(answer)
        with self.assertRaises((UpstreamError, RuntimeError)):
            (send or self.read)()

    def advance_pause(self, seconds, send=None):
        """A caller learns how long to wait without spending that time in the server."""
        now = self.clock.now
        starts = len(self.wire.starts)
        error = call("read", send or self.read)["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertEqual(error["details"]["retryAfter"], str(seconds))
        self.assertEqual((self.clock.now, len(self.wire.starts)), (now, starts))
        self.clock.advance(seconds)

    def read(self):
        return self.context.evs.http.get_json("/x")

    def next_start(self, since):
        """When the next allowed request starts, relative to `since`."""
        self.wire.starts.clear()
        self.assertEqual(self.read(), {"ok": True})
        return self.wire.offsets(since)


class PauseTest(PausedApiTestCase):
    def test_configured_minimum_sets_the_bare_pause_and_longest_in_call_retry(self):
        with self.subTest(advice=None):
            self.restarted(**ONCE, NCI_SIP_API_MIN_PAUSE_SECONDS="5")
            self.fail_once(refused(429))
            self.advance_pause(5)

        for advice, starts in (("5", [0, 5]), ("6", [0])):
            with self.subTest(advice=advice), deadline_scope(20):
                self.restarted(NCI_SIP_API_MIN_PAUSE_SECONDS="5", NCI_SIP_EVS_MAX_ATTEMPTS="2")
                now = self.start_recording()
                self.wire.script.append(refused(429, advice))
                answer = call("read", self.read)
                self.assertEqual(self.wire.offsets(now), starts)
                if advice == "5":
                    self.assertEqual(answer, {"ok": True})
                else:
                    self.assertEqual(answer["error"]["details"]["retryAfter"], "6")

    def test_configured_maximum_cuts_the_shared_pause_not_the_original_advice(self):
        self.restarted(**ONCE, NCI_SIP_API_MAX_PAUSE_SECONDS="90")
        now = self.start_recording()
        self.wire.script.append(refused(503, "300"))
        error = call("read", self.read)["error"]
        self.assertEqual(error["details"]["retryAfter"], "300")
        self.advance_pause(90)
        self.assertEqual(self.next_start(now), [90])

    def test_api_pause_capped_warns_once_only_for_safe_advice_above_the_maximum(self):
        warning = {
            "event": "api_pause_capped",
            "level": "WARNING",
            "surface": "evs",
            "requestedSeconds": 300,
            "appliedSeconds": 180,
        }
        echo = "00000300"
        for advice, maximum, expected in (
            ("300", "180", [warning]),
            ("120", "180", []),
            ("180", "180", []),
            (echo, "180", []),
            ("120", "90", [warning | {"requestedSeconds": 120, "appliedSeconds": 90}]),
        ):
            with self.subTest(advice=advice, maximum=maximum), captured() as stream:
                self.restarted(
                    **EVS_HTTPS_ONCE,
                    NCI_SIP_EVS_LICENSE_KEY=echo,
                    NCI_SIP_API_MAX_PAUSE_SECONDS=maximum,
                )
                self.fail_once(refused(429, advice))
                actual = records(stream, "api_pause_capped")
                for record in actual:
                    del record["timestamp"], record["correlationId"]
                self.assertEqual(actual, expected)

    def test_a_numeric_credential_echo_neither_warns_nor_extends_the_pause(self):
        self.restarted(**EVS_HTTPS_ONCE, NCI_SIP_EVS_LICENSE_KEY="300000.0")
        with captured() as stream:
            self.fail_once(refused(429, "300000"))
        paused = call("read", self.read)["error"]
        self.assertEqual(
            (records(stream, "api_pause_capped"), paused["details"]["retryAfter"]), ([], "2")
        )

    def test_only_overload_answers_pause_the_api(self):
        for status, pause in ((429, 2), (503, 2), (504, 2), (500, 0), (502, 0), (404, 0)):
            with self.subTest(status=status):
                now = self.start_recording()
                self.fail_once(refused(status))
                if pause:
                    self.advance_pause(pause)
                self.assertEqual(self.next_start(now), [pause])

    def test_a_pause_holds_every_client_of_its_api_and_no_other_api(self):
        context = self.context
        clients = {
            "evs": (context.evs.http.get_json, context.fhir.get_json),
            "cadsr": (
                lambda path: context.cadsr.match_http.post_json(path, {}),
                context.cadsr.http.get_json,
                context.cadsr.export_http.get_text,
            ),
            "ssis": (
                lambda path: context.ssis.sparql_http.post_form(path, {}, accept="*/*"),
                context.ssis.sparql_http.get_json,
            ),
        }
        for api, (first, *others) in clients.items():
            for other in others:
                with self.subTest(api=api, other=other):
                    now = self.start_recording()
                    self.fail_once(refused(503), send=lambda first=first: first("/x"))
                    for unaffected in clients.keys() - {api}:
                        clients[unaffected][0]("/x")
                    self.advance_pause(2, lambda other=other: other("/x"))
                    other("/x")
                    self.assertEqual(self.wire.offsets(now, api), [0, 2])
                    self.assertEqual(len(self.wire.starts), 4)
                    self.assertEqual({start.at for start in self.wire.starts[1:3]}, {now})

    def test_a_pause_honours_retry_after_between_two_seconds_and_the_ceiling(self):
        for advice, pause in (
            ("7", 7),
            ("Sun, 06 Nov 1994 08:49:37 GMT", 30),
            ("1", 2),
            ("soon", 2),
            # Longer than a call waits before its own retry; the API asked for it all the same.
            ("120", 120),
            ("181", 180),
        ):
            with (
                self.subTest(advice=advice),
                patch("nci_sip_mcp.http_client.datetime") as calendar,
            ):
                calendar.now.return_value = datetime(1994, 11, 6, 8, 49, 7, tzinfo=UTC)
                now = self.start_recording()
                self.fail_once(refused(503, advice))
                self.advance_pause(pause)
                self.assertEqual(self.next_start(now), [pause])

    def test_a_pause_starts_when_the_headers_arrive_not_after_the_error_body(self):
        now = self.start_recording()
        self.fail_once(refused(503, "5", SlowBody(self.clock, 3)))
        self.advance_pause(2)
        self.assertEqual(self.next_start(now), [5])

    def test_shared_pause_does_not_count_down_an_echoed_credential(self):
        # Match has a credential; export shares its pause but not its credential.
        self.restarted(
            NCI_SIP_CADSR_BASE_URL="https://cadsr.invalid",
            NCI_SIP_CADSR_CREDENTIAL="fixture:00000037",
        )
        self.wire.script.append(refused(503, "00000037"))
        with self.assertRaises(UpstreamError):
            self.context.cadsr.match_http.post_json("/x", {})
        self.clock.advance(1)
        with deadline_scope(1):
            answer = call("export", lambda: self.context.cadsr.export_http.get_text("/x"))
        error = answer["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertEqual(error["message"], "CADSR paused after overload. Retry after 1 second.")
        self.assertEqual(error["details"], {"surface": "cadsr", "retryAfter": "1"})

    def test_diagnostics_do_not_charge_the_callers_wait_to_the_next_start(self):
        self.start_recording()
        self.fail_once(refused(503, "150"))
        with captured() as logs:
            self.advance_pause(150)
            self.read()
        (request,) = records(logs, "upstream_request")
        self.assertNotIn("apiWaitMs", request)

    def test_a_buffered_provider_without_header_notice_pauses_on_return(self):
        starts, answers = [], [Exchange(503, {"Retry-After": "5"}, b"")]

        def answer(_on_start):
            # The policy reads the bounded error body itself, so the headers come with it.
            starts.append(self.clock.now)
            self.clock.advance(3)
            return answers.pop() if answers else Exchange(200, {}, b'{"ok": true}')

        with using_request_policy(ControlledRequests(answer)):
            self.restarted(**ONCE)
        with self.assertRaises(UpstreamError):
            self.read()
        self.advance_pause(5)
        self.read()
        self.assertEqual([at - starts[0] for at in starts], [0, 8])

    def test_a_late_answer_cannot_shorten_a_longer_pause(self):
        for during, after in (("30", "5"), ("5", "30")):
            with self.subTest(during=during, after=after):
                now = self.start_recording()

                def overlapping(during=during, after=after):
                    # Another caller is refused while this request is still in flight.
                    self.fail_once(refused(503, during))
                    refused(503, after)()

                self.fail_once(overlapping)
                self.assertEqual(self.wire.offsets(now), [0, 0])
                self.advance_pause(30)
                self.assertEqual(self.next_start(now), [30])


class RetryDuringPauseTest(PausedApiTestCase):
    def setUp(self):
        super().setUp()
        self.restarted()

    def test_a_retry_waits_for_the_rest_of_the_pause(self):
        for status, elapsed in ((503, 0), (429, 1.5)):
            with self.subTest(status=status):
                now = self.start_recording()
                self.wire.script.append(refused(status, "2", SlowBody(self.clock, elapsed)))
                self.assertEqual(self.read(), {"ok": True})
                self.assertEqual(self.wire.offsets(now), [0, 2])

    def test_deadline_free_retry_honours_uncapped_advice_from_header_arrival(self):
        self.restarted(NCI_SIP_API_MAX_PAUSE_SECONDS="10", NCI_SIP_EVS_MAX_ATTEMPTS="2")
        for elapsed in (0, 3):
            with self.subTest(body_seconds=elapsed):
                now = self.start_recording()
                self.wire.script.append(refused(503, "30", SlowBody(self.clock, elapsed)))
                self.assertEqual(self.read(), {"ok": True})
                self.assertEqual(self.wire.offsets(now), [0, 30])

    def test_interrupted_overload_body_keeps_the_header_status_and_retry_time(self):
        for failure in (OSError, HTTPException):
            with self.subTest(failure=failure, advice=30):
                self.assertEqual(self.interrupted_overload(failure, "30"), ([0, 30], {"ok": True}))
            with self.subTest(failure=failure, advice=61):
                starts, result = self.interrupted_overload(failure, "61")
                self.assertEqual(starts, [0])
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertEqual(
                    result["error"]["details"],
                    {"surface": "evs", "status": 503, "attempts": 1, "retryAfter": "61"},
                )

    def interrupted_overload(self, failure, advice):
        starts = []
        now = self.clock.now

        def answer(on_start):
            starts.append(self.clock.now - now)
            if len(starts) == 1:
                on_start.on_headers(503, advice)
                self.clock.advance(15)  # The shared pause has ended, but the advice has not.
                raise failure("body interrupted")
            return Exchange(200, {}, b'{"ok": true}')

        with using_request_policy(ControlledRequests(answer)):
            self.restarted(NCI_SIP_API_MAX_PAUSE_SECONDS="10", NCI_SIP_EVS_MAX_ATTEMPTS="2")
        result = call("read", self.read)
        return starts, result

    def test_an_ineligible_retry_preserves_the_original_overload_and_advice(self):
        for status, advice in ((503, None), (503, "7"), (429, "7"), (504, "7")):
            with self.subTest(status=status, advice=advice):
                self.restarted()
                now = self.start_recording()
                self.wire.script.append(refused(status, advice))
                with deadline_scope(1):
                    error = call("read", self.read).get("error", {})
                self.assertEqual(error.get("code"), "upstream_unavailable")
                details = {"surface": "evs", "status": status, "attempts": 1}
                if advice:
                    details["retryAfter"] = advice
                self.assertEqual(error["details"], details)
                self.assertEqual(self.wire.offsets(now), [0])
                self.assertEqual(self.clock.now, now, "it waited for nothing")

    def test_a_used_up_request_budget_is_named_before_the_pause(self):
        # A walk turns this refusal into a partial graph; the pause must not take its place.
        self.start_recording()
        self.wire.script.append(refused(503, "2"))
        with deadline_scope(1), budgeted(Budget(requests=1)):
            error = call("read", self.read).get("error", {})
        self.assertEqual(error.get("details", {}).get("bound"), "requests")

    def test_expiry_during_a_sent_retry_keeps_the_overload_and_counts_both_sends(self):
        for answer in (lambda: None, failing(TimeoutError())):
            with self.subTest(answer=answer):
                now = self.start_recording()

                def late(answer=answer):
                    self.clock.advance(1)
                    return answer()

                self.wire.script.extend((refused(429, "2"), late))
                with deadline_scope(3):
                    error = call("read", self.read)["error"]
                self.assertEqual(self.wire.offsets(now), [0, 2])
                self.assertEqual(error["code"], "upstream_unavailable")
                self.assertEqual(
                    error["details"],
                    {"surface": "evs", "attempts": 2, "status": 429, "retryAfter": "2"},
                )


class RecoveryTest(PausedApiTestCase):
    def test_a_rate_wait_ends_at_the_next_increase_even_before_a_start_ages_out(self):
        self.restarted({"evs": 3}, **ONCE)
        self.fail_once(refused(503))
        self.advance_pause(2)
        expiry = self.clock.now
        self.clock.advance(0.75)
        self.wire.starts.clear()
        with deadline_scope(1.5):
            for _ in range(5):
                self.read()
        self.assertEqual(self.wire.offsets(expiry), [0.75, 1, 1.75, 2, 2])

    def test_the_recovery_ramp_never_exceeds_the_configured_rate(self):
        self.restarted({"evs": 3}, **ONCE)
        self.fail_once(refused(503))
        self.advance_pause(2)
        expiry = self.clock.now
        self.clock.advance(2)
        self.wire.starts.clear()
        for _ in range(4):
            self.read()
        self.assertEqual(self.wire.offsets(expiry), [2, 2, 2, 3])

    def test_only_a_late_overload_extends_an_existing_pause(self):
        for status, remaining in ((503, 2), (500, 1), (200, 1)):
            with self.subTest(status=status):
                self.restarted(PILOT_RATES, **ONCE)
                now = self.clock.now

                def overlapping(status=status):
                    self.fail_once(refused(503, "5"))
                    self.clock.advance(4)
                    if status != HTTPStatus.OK:
                        refused(status)()

                self.wire.script.append(overlapping)
                result = call("read", self.read)
                self.assertEqual("error" in result, status != HTTPStatus.OK)
                self.advance_pause(remaining)
                self.assertEqual(self.next_start(now), [4 + remaining])

    def test_a_restart_forgets_the_pause_and_restores_the_full_rate(self):
        self.restarted(PILOT_RATES, **ONCE)
        self.fail_once(refused(503, "120"))
        self.restarted(PILOT_RATES, **ONCE)
        self.wire.starts.clear()
        now = self.clock.now
        for _ in range(5):
            self.read()
        self.assertEqual(self.wire.offsets(now), [0, 0, 0, 0, 1])

    def test_without_a_rate_a_restarted_server_runs_free_until_an_overload_pauses_it(self):
        # No warm-up: these are the first requests of a process with no rate set.
        now = self.clock.now
        for _ in range(12):
            self.read()
        self.assertEqual(self.wire.offsets(now), [0] * 12)
        self.fail_once(refused(503))
        self.advance_pause(2)
        self.assertEqual(self.next_start(now), [2])

    def test_an_unset_rate_reopens_at_expiry_even_with_a_request_in_flight(self):
        now = self.clock.now
        self.fail_once(refused(503))
        self.advance_pause(2)

        def overlapping():
            self.assertEqual(self.read(), {"ok": True})

        self.wire.script.append(overlapping)
        self.assertEqual(self.read(), {"ok": True})
        self.assertEqual(self.wire.offsets(now), [0, 2, 2])

    def test_a_non_overload_failure_at_expiry_does_not_renew_the_pause(self):
        for name, answer in {
            "no connection": failing(URLError("refused")),
            "server error": refused(500),
            "not found": refused(404),
            "unforeseen": failing(RuntimeError("defect")),
        }.items():
            with self.subTest(name):
                now = self.start_recording()
                self.fail_once(refused(503))
                self.advance_pause(2)
                self.fail_once(answer)
                self.assertEqual(self.wire.offsets(now), [0, 2])
                self.assertEqual(self.next_start(now + 2), [0])
