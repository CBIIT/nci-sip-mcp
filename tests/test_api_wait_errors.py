"""MCP callers can distinguish an upstream pause from a configured API rate limit."""

import json

from api_limits import LimitedApiTestCase, refused

from fakes import FakeEVS, FakeResponse


def evs_answer():
    return FakeResponse(json.dumps(FakeEVS().get_terminologies()).encode())


class ApiWaitErrorTest(LimitedApiTestCase):
    def test_overload_pause_reports_remaining_retry_delay_without_sending(self):
        self.restarted(NCI_SIP_EVS_MAX_ATTEMPTS="1")
        self.wire.script.append(refused(503, "180"))

        failed, first = self.tool("list_terminologies")
        self.assertTrue(failed, first)
        self.assertEqual(first["error"]["details"]["status"], 503)
        # 160 s remain, more than three times the default 50 s call budget.
        self.clock.advance(20)
        failed, second = self.tool("list_terminologies")

        self.assertEqual(len(self.wire.starts), 1)
        self.assertTrue(failed, second)
        error = second["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertEqual(error["details"]["surface"], "evs")
        self.assertEqual(error["details"]["retryAfter"], "160")
        self.assertRegex(error["message"], r"(?i)\bretry\b")
        self.assertNotIn("less work", error["message"].lower())

    def test_configured_rate_wait_beyond_deadline_remains_bound_exceeded(self):
        self.restarted({"evs": 1}, NCI_SIP_CALL_DEADLINE_SECONDS="0.25")
        self.wire.script.append(evs_answer)
        failed, first = self.tool("list_terminologies")
        self.assertFalse(failed, first)

        # The healthy start used the rolling one-second window; no overload occurred.
        failed, second = self.tool("list_terminologies")

        self.assertEqual(len(self.wire.starts), 1)
        self.assertTrue(failed, second)
        error = second["error"]
        self.assertEqual(error["code"], "bound_exceeded")
        self.assertEqual(error["details"], {"bound": "deadline", "limit": 250, "reached": 0})
        self.assertEqual(
            error["message"],
            "The upstream API wait exceeds the call budget. Retry later or ask for less work.",
        )
