"""Index searches run one at a time, inside the elapsed-time budget of their own call."""

import io
import json
import os
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from threading import Lock
from unittest.mock import patch

from index_cases import inactive_build

from fakes import concept
from nci_sip_mcp.bounds import deadline_scope
from nci_sip_mcp.cli import main
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.registry import invoke
from test_server import ServerFixture, pinned

WAIT = 10
WAITING_SEARCH_ACQUIRE = 2


class PausedProvider(HashingEmbeddingProvider):
    """Keeps the search for `slow` inside the engine until the test releases it."""

    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def embed(self, texts):
        texts = list(texts)
        if texts == ["slow"]:
            self.entered.set()
            if not self.release.wait(WAIT):
                raise TimeoutError("The test did not release the search")
        return super().embed(texts)


class IndexSearchTurnTest(ServerFixture):
    def setUp(self):
        super().setUp()
        invoke(self.context, "index_codes", ["C3262"])

    def search(self, query, seconds=WAIT):
        arguments = pinned(query=query, mode="semantic")
        with deadline_scope(seconds):
            return invoke(self.context, "search_concepts", **arguments)

    def cli_search_without_release(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "argv", ["nci-sip-mcp", "search", "Neoplasm", "--mode", "vector"]),
            patch.dict(os.environ, {"NCI_SIP_DATA_DIR": str(self.settings.data_dir)}, clear=True),
            patch("nci_sip_mcp.cli.Context", return_value=self.context),
            patch("nci_sip_mcp.cli.configure_logging"),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            status = main()
        return status, json.loads(stdout.getvalue()), stderr.getvalue()

    def test_a_search_waits_for_the_running_one_only_within_its_own_deadline(self):
        provider = self.context.embedding_provider = PausedProvider()
        with ThreadPoolExecutor(2) as pool:
            running = pool.submit(self.search, "slow")
            self.assertTrue(provider.entered.wait(WAIT))
            try:
                refused = pool.submit(self.search, "Neoplasm", 1.0).result(WAIT)
            finally:
                provider.release.set()
            self.assertEqual(refused["error"]["code"], "upstream_unavailable")
            self.assertIn("elapsed-time budget", refused["error"]["message"])
            self.assertEqual(len(running.result(WAIT)["results"]), 1)
        # The refused call leaves the next turn free.
        self.assertEqual(len(self.search("Neoplasm")["results"]), 1)

    def test_a_turn_that_comes_after_the_deadline_starts_no_search(self):
        now = [0.0]
        searched = []

        class CountingProvider(HashingEmbeddingProvider):
            def embed(self, texts):
                searched.append(list(texts))
                return super().embed(texts)

        class LateTurn:
            """The turn is given in time, but the waiting thread goes on after its deadline."""

            held = False

            def acquire(self, **_options):
                now[0] += 51
                self.held = True
                return True

            def release(self):
                self.held = False

        turn = LateTurn()
        self.context.embedding_provider = CountingProvider()
        with (
            patch("nci_sip_mcp.bounds.monotonic", side_effect=lambda: now[0]),
            patch("nci_sip_mcp.index_adapter._search_turn", turn),
        ):
            is_error, body = self.call("search_concepts", query="Neoplasm", mode="semantic")
        self.assertTrue(is_error, json.dumps(body))
        self.assertIn("elapsed-time budget", body["error"]["message"])
        self.assertEqual(searched, [])
        self.assertFalse(turn.held)

    def test_a_deadline_longer_than_a_lock_can_wait_still_allows_a_search(self):
        self.assertEqual(len(self.search("Neoplasm", threading.TIMEOUT_MAX * 2)["results"]), 1)

    def test_a_search_that_ends_after_its_deadline_is_an_error(self):
        now = [0.0]

        class LateProvider(HashingEmbeddingProvider):
            def embed(self, texts):
                now[0] += 51
                return super().embed(texts)

        self.context.embedding_provider = LateProvider()
        with patch("nci_sip_mcp.bounds.monotonic", side_effect=lambda: now[0]):
            is_error, body = self.call("search_concepts", query="Neoplasm", mode="semantic")
        self.assertTrue(is_error, json.dumps(body))
        self.assertEqual(body["error"]["code"], "upstream_unavailable")

    def test_a_search_waiting_for_its_turn_does_not_answer_from_a_replacement_build(self):
        provider = self.context.embedding_provider = PausedProvider()
        waiting_for_turn = threading.Event()
        turn = Lock()
        observed_acquires = 0
        acquire_lock = Lock()

        class ObservedTurn:
            def acquire(self, timeout=-1):
                nonlocal observed_acquires
                with acquire_lock:
                    observed_acquires += 1
                    if observed_acquires == WAITING_SEARCH_ACQUIRE:
                        waiting_for_turn.set()
                return turn.acquire(timeout=timeout)

            def release(self):
                turn.release()

        with (
            patch("nci_sip_mcp.index_adapter._search_turn", ObservedTurn()),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            running = pool.submit(self.search, "slow")
            self.assertTrue(provider.entered.wait(WAIT))
            waiting = pool.submit(self.search, "Neoplasm")
            try:
                self.assertTrue(waiting_for_turn.wait(WAIT))
                replacement = inactive_build(
                    self.local_index, [concept("C9", "Replacement", active=True)]
                )
                self.local_index.activate(replacement.build_id)
            finally:
                provider.release.set()
            self.assertEqual(len(running.result(WAIT)["results"]), 1)
            result = waiting.result(WAIT)

        self.assertIn("error", result, result)
        self.assertEqual(result["error"]["code"], "cursor_expired", result)
        self.assertNotIn("results", result)

    def test_cli_search_without_release_keeps_the_release_selected_before_waiting(self):
        provider = self.context.embedding_provider = PausedProvider()
        waiting_for_turn = threading.Event()
        turn = Lock()
        observed_acquires = 0
        acquire_lock = Lock()
        (selected_release,) = self.local_index.get_active_manifest().releases
        requested_release = selected_release.version
        replacement_release = "26.07e"

        class ObservedTurn:
            def acquire(self, timeout=-1):
                nonlocal observed_acquires
                with acquire_lock:
                    observed_acquires += 1
                    if observed_acquires == WAITING_SEARCH_ACQUIRE:
                        waiting_for_turn.set()
                return turn.acquire(timeout=timeout)

            def release(self):
                turn.release()

        with (
            patch("nci_sip_mcp.index_adapter._search_turn", ObservedTurn()),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            running = pool.submit(self.search, "slow")
            self.assertTrue(provider.entered.wait(WAIT))
            waiting = pool.submit(self.cli_search_without_release)
            try:
                self.assertTrue(waiting_for_turn.wait(WAIT))
                replacement = inactive_build(
                    self.local_index,
                    [concept("C3262", "Neoplasm after activation", version=replacement_release)],
                )
                self.local_index.activate(replacement.build_id)
            finally:
                provider.release.set()
            self.assertEqual(len(running.result(WAIT)["results"]), 1)
            status, result, stderr = waiting.result(WAIT)

        self.assertEqual(status, 1, (result, stderr))
        self.assertEqual(result["error"]["code"], "release_mismatch", result)
        self.assertEqual(
            result["error"]["details"],
            {
                "requested": requested_release,
                "served": [replacement_release],
                "source": "index",
            },
        )
        self.assertNotIn("hits", result)


if __name__ == "__main__":
    unittest.main()
