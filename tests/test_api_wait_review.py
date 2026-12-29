"""API wait contracts at the MCP and controlled HTTP entry points."""

from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import patch

from api_limits import LimitedApiTestCase, refused

from fakes import BufferedPolicy
from nci_sip_mcp.bounds import deadline_scope
from nci_sip_mcp.http_client import UpstreamUnavailableError
from nci_sip_mcp.request_policy import Exchange, using_request_policy


class RetryAdviceTest(LimitedApiTestCase):
    def overload(self, advice, **settings):
        self.restarted(NCI_SIP_EVS_MAX_ATTEMPTS="1", **settings)
        self.wire.starts.clear()
        self.wire.script.append(refused(503, advice))
        failed, answer = self.tool("list_terminologies")
        self.assertTrue(failed, answer)
        self.assertEqual(answer["error"]["details"]["status"], 503)

    def test_only_finite_seconds_and_http_dates_set_the_pause(self):
        cases = (
            ("non-finite seconds", "9" * 400, 2),
            ("email date, not HTTP", "Tue, 30 Jun 2015 23:59:59 +0000", 2),
            ("valid seconds", "7", 7),
            ("IMF-fixdate leap second", "Tue, 30 Jun 2015 23:59:60 GMT", 10),
            ("RFC 850 leap second", "Tuesday, 30-Jun-15 23:59:60 GMT", 10),
            ("asctime leap second", "Tue Jun 30 23:59:60 2015", 10),
        )
        with patch("nci_sip_mcp.http_client.datetime") as calendar:
            calendar.now.return_value = datetime(2015, 6, 30, 23, 59, 50, tzinfo=UTC)
            for label, advice, wait in cases:
                with self.subTest(label):
                    since = self.clock.now
                    self.overload(advice)
                    failed, answer = self.tool("list_terminologies")
                    self.assertFalse(failed, answer)
                    self.assertEqual(self.wire.offsets(since), [0, wait])

    def test_large_valid_retry_advice_is_capped_for_other_callers(self):
        reported = []
        for advice in (31_536_000, 63_072_000):
            self.overload(str(advice), NCI_SIP_CALL_DEADLINE_SECONDS="0.25")
            failed, answer = self.tool("list_terminologies")

            self.assertTrue(failed, answer)
            self.assertEqual(len(self.wire.starts), 1)
            self.assertEqual(answer["error"]["code"], "upstream_unavailable")
            delay = int(answer["error"]["details"]["retryAfter"])
            reported.append(delay)

            # The limit must bound the actual hold, not just the value printed in the error.
            self.clock.advance(delay)
            failed, answer = self.tool("list_terminologies")
            self.assertFalse(failed, answer)
            self.assertEqual(len(self.wire.starts), 2)

        # Both intervals exceed the ceiling. Check the clamp without pinning its value.
        self.assertEqual(reported[0], reported[1])
        self.assertGreater(reported[0], 2)  # Do not discard valid advice as if it were malformed.
        self.assertLess(reported[0], 31_536_000)


class GraphApiWaitTest(LimitedApiTestCase):
    def test_expiry_after_api_wait_returns_an_error_not_a_partial_graph(self):
        budget = 8.0
        for cause, rate, delay, sends, code in (
            ("configured rate", 1, 1, 1, "bound_exceeded"),
            ("overload", None, 2, 2, "upstream_unavailable"),
        ):
            with self.subTest(cause):
                self.restarted(
                    {"evs": rate} if rate else {}, NCI_SIP_CALL_DEADLINE_SECONDS=str(budget)
                )
                self.wire.starts.clear()
                if rate is None:
                    # The first frontier is usable. EVS overloads on the second frontier.
                    self.wire.script.extend((lambda: None, refused(503)))
                with self.wake_just_before_deadline(budget) as waits:
                    failed, answer = self.tool(
                        "get_concept_hierarchy",
                        terminology="ncit",
                        code="C1",
                        direction="child",
                        release="26.06e",
                        depth=2,
                    )

                self.assertEqual(waits, [delay])
                self.assertEqual(len(self.wire.starts), sends)
                self.assertTrue(failed, answer)
                self.assertEqual(set(answer), {"error"})
                self.assertEqual(answer["error"]["code"], code)

    @contextmanager
    def wake_just_before_deadline(self, budget):
        start = self.clock.now
        tick = 1 / 1024
        after_wait = False
        waits = []

        def wait(seconds):
            nonlocal after_wait
            if seconds:
                waits.append(seconds)
                # The worker wakes late but is still inside the budget at its first check.
                self.clock.now = start + budget - 2 * tick
                after_wait = True

        def monotonic():
            now = self.clock.now
            if after_wait:
                self.clock.advance(tick)
            return now

        with (
            patch("nci_sip_mcp.bounds.monotonic", monotonic),
            patch.object(self.context.evs.http, "sleep", wait),
        ):
            yield waits


class TimingPolicy(BufferedPolicy):
    """Record the timeout a provider would use once admitted to transport."""

    def __init__(self, url, clock):
        super().__init__(url)
        self.clock = clock
        self.starts = []

    def exchange(self, *, timeout_seconds, response_limit, on_start):
        def send():
            self.starts.append((self.clock.now, on_start.timeout_seconds))
            if len(self.starts) == 1:
                return Exchange(503, {}, b"{}")
            return Exchange(200, {}, b'{"ok": true}')

        return on_start.invoke(admit=lambda: None, operation=send)


class ControlledApiWaitTest(LimitedApiTestCase):
    def test_provider_uses_the_timeout_left_when_transport_starts(self):
        policy = TimingPolicy(self.settings.evs_base_url + "/x", self.clock)
        with using_request_policy(policy):
            self.restarted(NCI_SIP_EVS_MAX_ATTEMPTS="1")
        read = self.context.evs.http.get_json
        with self.assertRaises(UpstreamUnavailableError):
            read("/x")

        since = self.clock.now
        with deadline_scope(8):
            result = read("/x")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(policy.starts[1:], [(since + 2, 6)])
