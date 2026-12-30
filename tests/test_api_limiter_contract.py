"""Caller contracts for the rolling start window, timed pause and per-API call cap."""

import asyncio
from threading import Event
from unittest.mock import patch

from api_limits import LimitedApiTestCase, SlowBody, refused

from nci_sip_mcp.registry import invoke


class ApiLimiterContractTest(LimitedApiTestCase):
    def test_a_configured_rate_is_available_in_full_at_server_start(self):
        self.restarted({"evs": 4}, NCI_SIP_CALL_DEADLINE_SECONDS="0.25")
        since = self.clock.now

        for _ in range(4):
            failed, answer = self.concept()
            self.assertFalse(failed, answer)

        self.assertEqual(self.wire.offsets(since, "evs"), [0] * 4)

    def test_recovery_allowance_doubles_by_time_even_after_not_found(self):
        self.restarted(
            {"evs": 4}, NCI_SIP_EVS_MAX_ATTEMPTS="1", NCI_SIP_CALL_DEADLINE_SECONDS="0.25"
        )
        self.wire.script.append(refused(503))
        failed, overload = self.concept()
        self.assertTrue(failed, overload)
        self.assertEqual(overload["error"]["details"]["status"], 503)
        self.clock.advance(2)
        expiry = self.clock.now

        for second, allowance in enumerate((1, 2, 4, 4)):
            self.clock.now = expiry + second
            self.wire.starts.clear()
            self.wire.script.append(refused(404))
            failed, missing = self.concept()
            self.assertTrue(failed, missing)
            self.assertEqual(missing["error"]["code"], "not_found")
            for _ in range(allowance - 1):
                failed, answer = self.concept()
                self.assertFalse(failed, f"recovery second {second}: {answer}")
            failed, full = self.concept()
            self.assertTrue(failed, full)
            self.assertEqual(full["error"]["code"], "bound_exceeded")
            self.assertEqual(full["error"]["details"]["bound"], "deadline")
            self.assertEqual(self.wire.offsets(expiry, "evs"), [second] * allowance)

    def test_each_overload_at_expiry_starts_the_same_two_second_pause(self):
        self.restarted(NCI_SIP_EVS_MAX_ATTEMPTS="1")
        self.wire.script.extend((refused(503), refused(503)))
        since = self.clock.now
        for offset in (0, 2):
            self.clock.now = since + offset
            failed, overload = self.concept()
            self.assertTrue(failed, overload)
            self.assertEqual(overload["error"]["details"]["status"], 503)
            failed, paused = self.concept()
            self.assertTrue(failed, paused)
            self.assertEqual(paused["error"]["code"], "upstream_unavailable")
            self.assertEqual(paused["error"]["details"], {"surface": "evs", "retryAfter": "2"})

        self.clock.advance(2)
        failed, answer = self.concept()
        self.assertFalse(failed, answer)
        self.assertEqual(self.wire.offsets(since, "evs"), [0, 2, 4])

    def test_traversal_refuses_overload_without_returning_a_verified_partial_graph(self):
        for advice, eligible_waits in (("7", []), ("2", [2])):
            with self.subTest(advice=advice):
                self.restarted(NCI_SIP_CALL_DEADLINE_SECONDS="8", NCI_SIP_EVS_MAX_ATTEMPTS="2")
                self.wire.starts.clear()
                # The seed and its child are usable. The next frontier gets this overload.
                self.wire.script.extend((lambda: None, lambda: None, refused(503, advice)))
                waits = []

                def late_wake(seconds, waits=waits):
                    waits.append(seconds)
                    self.clock.advance(8.25)

                with patch.object(self.context.evs.http, "sleep", late_wake):
                    failed, answer = self.tool(
                        "get_concept_hierarchy",
                        terminology="ncit",
                        code="C1",
                        direction="child",
                        release="26.06e",
                        depth=2,
                    )

                self.assertTrue(failed, answer)
                self.assertEqual(set(answer), {"error"})
                self.assertEqual(answer["error"]["code"], "upstream_unavailable")
                self.assertEqual(
                    answer["error"]["details"],
                    {"surface": "evs", "attempts": 1, "status": 503, "retryAfter": advice},
                )
                self.assertEqual(waits, eligible_waits)
                self.assertEqual(len(self.wire.starts), 3)

    def test_an_overload_retry_blocked_by_the_rate_window_keeps_the_http_cause(self):
        self.restarted({"evs": 1}, NCI_SIP_CALL_DEADLINE_SECONDS="2.5")
        self.wire.script.append(refused(503, "2"))
        since = self.clock.now

        async def interact(client):
            loop = asyncio.get_running_loop()
            retry_woke, release_retry = asyncio.Event(), Event()

            def wait(seconds):
                self.clock.sleep(seconds)
                loop.call_soon_threadsafe(retry_woke.set)
                if not release_retry.wait(15):
                    raise AssertionError("the test did not release the retry")

            with patch.object(self.context.evs.http, "sleep", wait):
                original = asyncio.create_task(client.call_tool("list_terminologies", {}))
                try:
                    await asyncio.wait_for(retry_woke.wait(), 6)
                    # Take the single EVS start at pause expiry before the first caller retries.
                    other = await client.call_tool(
                        "get_concept", {"terminology": "ncit", "code": "C1", "release": "26.06e"}
                    )
                    self.assertFalse(other.is_error, other.structured_content)
                finally:
                    release_retry.set()
                    result = await original
                return result

        result = self.session(interact)

        self.assertEqual(self.wire.offsets(since, "evs"), [0, 2])
        self.assertTrue(result.is_error, result.structured_content)
        error = result.structured_content["error"]
        self.assertEqual(error["code"], "upstream_unavailable", error)
        self.assertEqual(
            error["details"], {"surface": "evs", "attempts": 1, "status": 503, "retryAfter": "2"}
        )

    def test_traversal_keeps_overload_when_its_error_body_outlasts_the_deadline(self):
        self.restarted(NCI_SIP_CALL_DEADLINE_SECONDS="8")
        self.wire.script.extend(
            (lambda: None, lambda: None, refused(503, "7", SlowBody(self.clock, 9)))
        )

        failed, answer = self.tool(
            "get_concept_hierarchy",
            terminology="ncit",
            code="C1",
            direction="child",
            release="26.06e",
            depth=2,
        )

        self.assertEqual(len(self.wire.starts), 3)
        self.assertTrue(failed, answer)
        self.assertEqual(set(answer), {"error"})
        self.assertEqual(answer["error"]["code"], "upstream_unavailable")
        self.assertEqual(
            answer["error"]["details"],
            {"surface": "evs", "attempts": 1, "status": 503, "retryAfter": "7"},
        )

    def test_deadline_free_index_command_retries_overload_advice_up_to_sixty_seconds(self):
        for status, advice, retries in ((503, 3, True), (429, 60, True), (503, 61, False)):
            with self.subTest(status=status, advice=advice):
                self.restarted(
                    NCI_SIP_INDEX_BATCH_SIZE="1",
                    NCI_SIP_CALL_DEADLINE_SECONDS="1",
                    NCI_SIP_EVS_MAX_ATTEMPTS="2",
                )
                since = self.clock.now
                self.wire.starts.clear()
                self.wire.script.extend([lambda: None] * 3 + [refused(status, str(advice))])

                built = invoke(self.context, "index_codes", ["C1", "C2", "C3", "C4"])

                if retries:
                    self.assertEqual(built.get("concepts"), 4, built)
                    self.assertEqual(self.wire.offsets(since, "evs"), [0] * 4 + [advice] * 2)
                else:
                    self.assertEqual(built["error"]["code"], "upstream_unavailable")
                    self.assertEqual(
                        built["error"]["details"],
                        {
                            "surface": "evs",
                            "attempts": 1,
                            "status": status,
                            "retryAfter": str(advice),
                        },
                    )
                    self.assertEqual(self.wire.offsets(since, "evs"), [0] * 4)

    def test_configured_tool_start_limit_counts_completed_calls_in_the_same_second(self):
        self.restarted(NCI_SIP_TOOL_STARTS_PER_SECOND="2")

        async def interact(client):
            return [await client.call_tool("list_terminologies", {}) for _ in range(3)]

        with patch("time.monotonic_ns", return_value=0):
            first, second, third = self.session(interact)

        self.assertFalse(first.is_error, first.structured_content)
        self.assertFalse(second.is_error, second.structured_content)
        self.assertTrue(third.is_error, third.structured_content)
        error = third.structured_content["error"]
        self.assertEqual(error["code"], "bound_exceeded")
        self.assertEqual(
            error["details"],
            {"bound": "tool_starts_per_window", "limit": 2, "reached": 2, "windowMs": 1000},
        )

    def test_configured_process_limit_refuses_even_a_different_api(self):
        self.restarted(NCI_SIP_MAX_CONCURRENT_CALLS="2", NCI_SIP_API_MAX_CONCURRENT_CALLS="2")
        _, cadsr = self.calls_during_evs(2)
        self.assertTrue(cadsr.is_error, cadsr.structured_content)
        error = cadsr.structured_content["error"]
        self.assertEqual(error["code"], "bound_exceeded")
        self.assertEqual(
            error["details"], {"bound": "concurrent_mcp_calls", "limit": 2, "reached": 2}
        )
        self.assertEqual([start.api for start in self.wire.starts], ["evs", "evs"])

    def test_configured_api_limit_refuses_the_third_evs_call_but_not_cadsr(self):
        self.restarted(NCI_SIP_API_MAX_CONCURRENT_CALLS="2")
        self.assert_api_limit(2)

    def test_the_ninth_running_evs_call_is_refused_while_cadsr_is_admitted(self):
        self.assert_api_limit(8)

    def assert_api_limit(self, limit):
        beyond, cadsr = self.calls_during_evs(limit)
        self.assertFalse(cadsr.is_error, cadsr.structured_content)
        self.assertTrue(beyond.is_error, beyond.structured_content)
        error = beyond.structured_content["error"]
        self.assertEqual(error["code"], "bound_exceeded")
        self.assertEqual(
            error["details"], {"bound": "concurrent_api_calls", "limit": limit, "reached": limit}
        )
        self.assertEqual([start.api for start in self.wire.starts], ["evs"] * limit + ["cadsr"])

    def calls_during_evs(self, count):
        async def interact(client):
            loop = asyncio.get_running_loop()
            arrived, release = asyncio.Queue(), Event()

            def hold():
                loop.call_soon_threadsafe(arrived.put_nowait, None)
                if not release.wait(20):
                    raise AssertionError("the test did not release an EVS request")

            async def evs():
                return await client.call_tool("list_terminologies", {})

            self.wire.script.extend([hold] * count)
            running = [asyncio.create_task(evs()) for _ in range(count)]
            try:
                for _ in running:
                    await asyncio.wait_for(arrived.get(), 10)
                beyond = await asyncio.wait_for(evs(), 6)
                cadsr = await client.call_tool("get_data_element", {"publicId": "123"})
            finally:
                release.set()
                completed = await asyncio.gather(*running)
            return beyond, cadsr, completed

        since = self.clock.now
        beyond, cadsr, completed = self.session(interact)
        self.assertEqual(self.clock.now, since)
        for result in completed:
            self.assertFalse(result.is_error, result.structured_content)
        return beyond, cadsr
