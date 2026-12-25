"""Index searches run one at a time, inside the elapsed-time budget of their own call."""

import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from nci_sip_mcp.bounds import deadline_scope
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.registry import invoke
from test_server import ServerFixture, pinned

WAIT = 10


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


if __name__ == "__main__":
    unittest.main()
