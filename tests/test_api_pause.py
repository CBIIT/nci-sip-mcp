"""After 429, 503 or 504 an upstream API rests for every caller of the server (#1482)."""

from datetime import UTC, datetime
from itertools import pairwise
from threading import Event, Thread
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


class HeldRequest:
    """A request in its own thread that has left the process and has no answer yet."""

    def __init__(self, case, answer):
        self.sent, self.let_go = Event(), Event()
        self.result = None

        def held():
            self.sent.set()
            self.let_go.wait(10)
            return answer()

        case.wire.script.append(held)
        self.thread = Thread(target=self.run, args=(case.read,))
        self.thread.start()
        case.addCleanup(self.finish)
        case.assertTrue(self.sent.wait(10), "the request did not start")

    def run(self, read):
        self.result = call("read", read)

    def finish(self):
        """Let the answer arrive and the caller deal with it."""
        self.let_go.set()
        self.thread.join(10)
        return self.result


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
        return self.answer()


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

    def assert_climbs(self, since, limit):
        """One start in the first second, twice as many in each next one, up to the limit."""
        seconds = [int(offset) for offset in self.wire.offsets(since)]
        counts = [seconds.count(second) for second in range(seconds[-1])]
        self.assertEqual(counts, [min(2**second, limit) for second in range(len(counts))])
        self.assertEqual(counts[-1], limit)


class PauseTest(PausedApiTestCase):
    def test_only_overload_answers_pause_the_api(self):
        for status, pause in ((429, 2), (503, 2), (504, 2), (500, 0), (502, 0), (404, 0)):
            with self.subTest(status=status):
                now = self.steady()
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
                    now = self.steady()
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
                now = self.steady()
                self.fail_once(refused(503, advice))
                self.advance_pause(pause)
                self.assertEqual(self.next_start(now), [pause])

    def test_a_pause_starts_when_the_headers_arrive_not_after_the_error_body(self):
        now = self.steady()
        self.fail_once(refused(503, "5", SlowBody(self.clock, 3)))
        self.advance_pause(2)
        self.assertEqual(self.next_start(now), [5])

    def test_shared_pause_does_not_count_down_an_echoed_credential(self):
        # Match has a credential; export shares its pause but not its credential.
        self.restarted(NCI_SIP_CADSR_CREDENTIAL="fixture:00000037")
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

    def test_the_longer_pause_after_a_failed_trial_also_starts_at_its_headers(self):
        now = self.steady()
        self.fail_once(refused(503))
        self.advance_pause(2)
        self.fail_once(refused(503, body=SlowBody(self.clock, 3)))
        self.assertEqual(self.wire.offsets(now), [0, 2])
        self.advance_pause(1)
        self.assertEqual(self.next_start(now), [6])

    def test_diagnostics_do_not_charge_the_callers_wait_to_the_next_start(self):
        self.steady()
        self.fail_once(refused(503, "150"))
        with captured() as logs:
            self.advance_pause(150)
            self.read()
        (request,) = records(logs, "upstream_request")
        self.assertNotIn("apiWaitMs", request)

    def test_a_buffered_provider_without_header_notice_pauses_on_return(self):
        starts, answers = [], [Exchange(503, {"Retry-After": "5"}, b"")]

        def answer():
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
                now = self.steady()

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
        for answer, pause in ((refused(503), 2), (refused(429, "7"), 7)):
            with self.subTest(pause=pause):
                now = self.steady()
                self.wire.script.append(answer)
                self.assertEqual(self.read(), {"ok": True})
                self.assertEqual(self.wire.offsets(now), [0, pause])

    def test_a_retry_that_the_pause_leaves_no_time_for_reports_the_pause(self):
        for status, advice in ((503, None), (503, "7"), (429, "7"), (504, "7")):
            with self.subTest(status=status, advice=advice):
                self.restarted()
                now = self.steady()
                self.wire.script.append(refused(status, advice))
                with deadline_scope(1):
                    error = call("read", self.read).get("error", {})
                self.assertEqual(error.get("code"), "upstream_unavailable")
                self.assertEqual(error["details"], {"surface": "evs", "retryAfter": advice or "2"})
                self.assertEqual(self.wire.offsets(now), [0])
                self.assertEqual(self.clock.now, now, "it waited for nothing")

    def test_a_used_up_request_budget_is_named_before_the_pause(self):
        # A walk turns this refusal into a partial graph; the pause must not take its place.
        self.steady()
        self.wire.script.append(refused(503, "7"))
        with deadline_scope(1), budgeted(Budget(requests=1)):
            error = call("read", self.read).get("error", {})
        self.assertEqual(error.get("details", {}).get("bound"), "requests")


class RecoveryTest(PausedApiTestCase):
    def test_one_request_tries_the_api_again_while_others_return_at_once(self):
        self.steady()
        self.fail_once(refused(503))
        self.advance_pause(2)
        others = []

        def trial():
            # A second caller, while the trial is still without an answer.
            with deadline_scope(5):
                others.append(call("read", self.read))
            others.append(len(self.wire.starts))

        self.wire.starts.clear()
        self.wire.script.append(trial)
        since = self.clock.now
        self.assertEqual(self.read(), {"ok": True})

        refusal, starts = others
        self.assertEqual(refusal.get("error", {}).get("code"), "upstream_unavailable")
        self.assertEqual(self.clock.now, since)
        self.assertEqual(starts, 1)

    def late_overload_during_a_trial(self, trial_answer):
        """The trial, still in flight, after an older request brought a pause of 5 s."""
        self.steady()
        late = HeldRequest(self, refused(503, "5"))
        self.fail_once(refused(503))
        self.advance_pause(2)
        trial = HeldRequest(self, trial_answer)
        late.finish()
        return trial, self.clock.now

    def test_a_late_overload_extends_the_pause_and_leaves_the_trial_alone(self):
        trial, _began = self.late_overload_during_a_trial(lambda: None)
        self.wire.starts.clear()
        waits = self.clock.waits
        with deadline_scope(5):
            known = call("read", self.read)
        self.assertEqual(self.clock.waits, waits, "a pause that cannot fit is refused at once")
        self.clock.advance(6)
        with deadline_scope(1):
            in_flight = call("read", self.read)
        for refusal, delay in ((known, "5"), (in_flight, "1")):
            self.assertEqual(refusal["error"]["code"], "upstream_unavailable")
            self.assertEqual(refusal["error"]["details"], {"surface": "evs", "retryAfter": delay})
        self.assertEqual(self.wire.starts, [], "a second trial started beside the first")
        self.assertEqual(trial.finish(), {"ok": True})
        self.assertEqual(self.next_start(self.clock.now), [0])

    def test_a_successful_trial_does_not_end_a_pause_that_came_after_it(self):
        trial, began = self.late_overload_during_a_trial(lambda: None)
        self.clock.advance(1)
        self.assertEqual(trial.finish(), {"ok": True})
        self.advance_pause(4)
        self.assertEqual(self.next_start(began), [5])

    def test_a_success_from_before_a_pause_does_not_end_it(self):
        self.restarted(PILOT_RATES, **ONCE)
        self.steady()
        self.fail_once(refused(503))
        self.advance_pause(2)
        # The trial takes half a second; then one start each before and after the next step up.
        self.wire.script.append(lambda: self.clock.advance(0.5))
        self.read()
        early = HeldRequest(self, lambda: None)
        self.clock.advance(1)
        self.fail_once(refused(503))
        now = self.clock.now
        self.assertEqual(early.finish(), {"ok": True})
        self.advance_pause(2)
        self.assertEqual(self.next_start(now), [2])

    def test_a_trial_that_fails_after_a_late_overload_still_doubles_the_pause(self):
        for status in (503, 500):
            with self.subTest(status=status):
                self.restarted(**ONCE)
                trial, began = self.late_overload_during_a_trial(refused(status))
                self.clock.advance(4)
                self.assertIn("error", trial.finish())
                self.advance_pause(4)
                self.assertEqual(self.next_start(began), [8])

    def test_a_caller_can_retry_as_soon_as_the_recovery_trial_finishes(self):
        for left in (1 / 32, 10):
            with self.subTest(left=left):
                self.restarted(**ONCE)
                self.steady()
                self.fail_once(refused(503))
                self.advance_pause(2)
                trial = HeldRequest(self, lambda: None)
                now = self.clock.now
                with deadline_scope(left):
                    refusal = call("read", self.read)["error"]
                    self.assertEqual(refusal["details"], {"surface": "evs", "retryAfter": "1"})
                    self.assertEqual(trial.finish(), {"ok": True})
                    self.assertEqual(call("read", self.read), {"ok": True})
                self.assertEqual(self.clock.now, now)

    def test_a_rate_wait_never_sleeps_past_its_deadline_beside_a_startup_trial(self):
        self.restarted(PILOT_RATES, **ONCE)
        HeldRequest(self, lambda: None)
        for seconds in (1 / 256, 1 / 32):  # below and above the shortest recheck
            with self.subTest(milliseconds=seconds * 1000):
                ends, sleeps = self.clock.now + seconds, []

                def sleep(wait, ends=ends, sleeps=sleeps):
                    sleeps.append((wait, ends - self.clock.now))
                    self.clock.sleep(wait)

                self.context.evs.http.sleep = sleep
                with deadline_scope(seconds):
                    refusal = call("read", self.read)
                self.assertEqual(refusal.get("error", {}).get("code"), "bound_exceeded")
                self.assertTrue(sleeps)
                for wait, left in sleeps:
                    self.assertLessEqual(wait, left)
                self.assertEqual(self.clock.now, ends)

    def test_a_controlled_caller_names_the_api_only_for_a_trial_refusal(self):
        # Each look at the clock takes a tick, so over all budgets the time ends at every look.
        tick, refusals = 1 / 1024, []

        def ticking():
            self.clock.advance(tick)
            return self.clock.now

        def trial():
            with patch("nci_sip_mcp.bounds.monotonic", ticking):
                for ticks in range(1, 65):
                    with deadline_scope(ticks * tick):
                        refusals.append(call("read", self.read)["error"])
            return Exchange(200, {}, b'{"ok": true}')

        overload = [Exchange(503, {}, b"")]
        with using_request_policy(
            ControlledRequests(lambda: overload.pop() if overload else trial())
        ):
            self.restarted(**ONCE)
        with self.assertRaises(UpstreamError):
            self.read()
        self.advance_pause(2)
        self.assertEqual(self.read(), {"ok": True})
        self.assertEqual(len(refusals), 64)
        for ticks, error in enumerate(refusals, 1):
            with self.subTest(ticks=ticks):
                self.assertEqual(error["code"], "upstream_unavailable")
                if error["details"] != {"attempts": 0}:
                    self.assertEqual(error["details"], {"surface": "evs", "retryAfter": "1"})

    def test_after_the_trial_the_rate_doubles_each_second_up_to_the_limit(self):
        self.restarted(PILOT_RATES, **ONCE)
        now = self.steady()
        self.fail_once(refused(503, "7"))
        self.advance_pause(7)
        self.wire.starts.clear()
        for _ in range(24):
            self.read()
        self.assert_climbs(now + 7, limit=4)

    def test_a_restarted_server_forgets_the_pause_and_climbs_from_the_lowest_step(self):
        self.restarted(PILOT_RATES, **ONCE)
        now = self.steady()
        self.fail_once(refused(503, "120"))
        self.restarted(PILOT_RATES, **ONCE)
        self.wire.starts.clear()
        for _ in range(24):
            self.read()
        self.assert_climbs(now, limit=4)

    def test_without_a_rate_a_restarted_server_runs_free_until_an_overload_pauses_it(self):
        # No warm-up: these are the first requests of a process with no rate set.
        now = self.clock.now
        for _ in range(12):
            self.read()
        self.assertEqual(self.wire.offsets(now), [0] * 12)
        self.fail_once(refused(503))
        self.advance_pause(2)
        self.assertEqual(self.next_start(now), [2])

    def test_without_a_rate_a_successful_trial_frees_the_api_at_once(self):
        now = self.clock.now
        self.fail_once(refused(503))
        self.advance_pause(2)
        self.assertEqual(self.read(), {"ok": True})
        self.assertEqual(self.wire.offsets(now), [0, 2])
        # The trial has its answer; 12 more requests at that same moment need no spacing.
        for _ in range(12):
            self.read()
        self.assertEqual(self.wire.offsets(now), [0, 2] + [2] * 12)

    def test_each_failed_trial_doubles_the_pause_up_to_a_minute(self):
        self.steady()
        self.fail_once(refused(503))
        for delay in (2, 4, 8, 16, 32, 60, 60):
            self.advance_pause(delay)
            self.fail_once(refused(503))
        starts = [start.at for start in self.wire.starts]
        pauses = [after - before for before, after in pairwise(starts)]
        self.assertEqual(pauses, [2, 4, 8, 16, 32, 60, 60])

    def test_a_failed_trial_preserves_advice_above_the_local_backoff_ceiling(self):
        self.steady()
        self.fail_once(refused(503))
        self.advance_pause(2)
        self.fail_once(refused(503))
        self.advance_pause(4)
        self.fail_once(refused(503, "120"))
        since = self.clock.now
        self.advance_pause(120)
        self.assertEqual(self.next_start(since), [120])

    def test_a_new_overload_after_recovery_starts_with_the_short_pause_again(self):
        self.steady()
        for delay in (2, 4, 8, 16):
            self.fail_once(refused(503))
            self.advance_pause(delay)
        now = self.steady()
        self.fail_once(refused(503))
        self.advance_pause(2)
        self.assertEqual(self.next_start(now), [2])

    def test_a_trial_without_an_overload_answer_never_blocks_the_api_for_good(self):
        for name, answer in {
            "no connection": failing(URLError("refused")),
            "server error": refused(500),
            "not found": refused(404),
            "unforeseen": failing(RuntimeError("defect")),
        }.items():
            with self.subTest(name):
                now = self.steady()
                self.fail_once(refused(503))
                self.advance_pause(2)
                self.fail_once(answer)
                self.assertEqual(self.wire.offsets(now), [0, 2])
                self.advance_pause(4)
                self.assertEqual(self.next_start(now + 2), [4])
