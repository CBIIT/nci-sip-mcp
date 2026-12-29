"""MCP callers can distinguish an upstream pause from a configured API rate limit."""

import asyncio
import json
from threading import Event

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

    def test_recovery_trial_refusal_names_service_and_when_to_retry_without_sending(self):
        self.restarted(NCI_SIP_EVS_MAX_ATTEMPTS="1", NCI_SIP_CALL_DEADLINE_SECONDS="0.25")
        self.wire.script.append(refused(503))
        failed, first = self.tool("list_terminologies")
        self.assertTrue(failed, first)
        self.assertEqual(first["error"]["details"]["status"], 503)
        self.clock.advance(3)  # Past the 2 s pause; only the trial will hold the next caller.

        async def interact(client):
            loop = asyncio.get_running_loop()
            trial_sent, release_trial = asyncio.Event(), Event()

            def hold_trial():
                loop.call_soon_threadsafe(trial_sent.set)
                if not release_trial.wait(10):
                    raise AssertionError("the test did not release the recovery trial")
                return evs_answer()

            self.wire.script.append(hold_trial)
            trial = asyncio.create_task(client.call_tool("list_terminologies", {}))
            try:
                await asyncio.wait_for(trial_sent.wait(), 6)
                since = self.clock.now
                result = await client.call_tool("list_terminologies", {})
                self.assertEqual(self.clock.now, since, "the caller waited for the trial")
                self.assertFalse(trial.done(), "the trial must still be in flight at refusal")
                self.assertEqual(len(self.wire.starts), 2)
                return result
            finally:
                release_trial.set()
                await trial

        result = self.session(interact)

        self.assertTrue(result.is_error, result.content)
        error = result.structured_content["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertEqual(error["details"]["surface"], "evs")
        self.assertEqual(error["details"]["retryAfter"], "1")
        self.assertIn("EVS", error["message"])
        self.assertNotIn("0.05", error["message"])
        self.assertRegex(error["message"], r"(?i)\bretry\b.*\btrial\b")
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
