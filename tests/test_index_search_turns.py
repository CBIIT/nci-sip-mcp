"""Index searches run one at a time, inside the elapsed-time budget of their own call."""

import base64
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

from fakes import concept, release
from nci_sip_mcp.bounds import deadline_scope
from nci_sip_mcp.cli import main
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.indexing import SemanticIndex
from nci_sip_mcp.invocation import IndexCompatibilityError, IndexStateError
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.release_selection import SessionRelease, session_scope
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

    def test_a_first_page_waiting_for_its_turn_uses_a_same_release_replacement(self):
        """A waiting no-cursor page uses the replacement build when it still serves the pin.

        Returning cursor_expired for a first page would discard an answerable search; older tests
        cover expiration only for continuations. This deterministic MCP search boundary holds the
        search turn with Events and checks replacement records, provenance, and cursor build.
        """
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
                    self.local_index,
                    [
                        concept(f"C{i}", f"Neoplasm replacement {i}", active=True)
                        for i in range(100, 111)
                    ],
                )
                self.local_index.activate(replacement.build_id)
            finally:
                provider.release.set()
            self.assertEqual(len(running.result(WAIT)["results"]), 1)
            result = waiting.result(WAIT)

        self.assertNotIn("error", result, result)
        self.assertEqual(result["totalKnown"], 11, result)
        self.assertEqual(len(result["results"]), 10)
        names = {hit["concept"]["name"] for hit in result["results"]}
        self.assertEqual(len(names), 10)
        self.assertTrue(all(name.startswith("Neoplasm replacement ") for name in names))
        self.assertTrue(
            all(
                hit["concept"]["provenance"]["release"]["identifier"] == "26.06e"
                and hit["concept"]["provenance"]["servedBy"] == "index"
                for hit in result["results"]
            )
        )
        cursor = json.loads(base64.urlsafe_b64decode(result["nextCursor"]))
        self.assertEqual(cursor["build"], replacement.build_id)

    def test_a_first_page_retries_after_same_release_engine_state_failure(self):
        """A state failure after same-release activation retries once and returns replacement data.

        A regression that surfaces the stale-engine error instead of retrying, or retries against
        the previous build, breaks the first-page contract. Existing turn tests cover activation
        while queued, not an engine state failure; the registered MCP search result is the boundary.
        """
        replacement = inactive_build(
            self.local_index, [concept("C9", "Neoplasm replacement", active=True)]
        )
        find_page = SemanticIndex.search_page
        attempts = []

        def replace_then_fail_once(index, *args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                self.local_index.activate(replacement.build_id)
                raise IndexStateError("The original search snapshot is no longer active")
            return find_page(index, *args, **kwargs)

        with patch.object(SemanticIndex, "search_page", replace_then_fail_once):
            result = self.search("Neoplasm")

        self.assertNotIn("error", result, result)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(result["totalKnown"], 1)
        self.assertEqual(result["results"][0]["concept"]["code"], "C9")
        self.assertEqual(result["results"][0]["concept"]["name"], "Neoplasm replacement")

    def test_a_first_page_stops_after_a_second_engine_failure(self):
        """A failed first retry is returned after exactly two attempts.

        Retrying indefinitely or converting a second engine failure into success would hide a
        persistent fault. Existing tests do not bound first-page engine retries; this MCP search
        boundary verifies both the attempt count and the caller-visible error.
        """
        replacement = inactive_build(
            self.local_index, [concept("C9", "Neoplasm replacement", active=True)]
        )
        attempts = []

        def fail_twice(index, *args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                self.local_index.activate(replacement.build_id)
                raise IndexCompatibilityError("The original search snapshot is incompatible")
            raise IndexStateError("The replacement search also failed")

        with patch.object(SemanticIndex, "search_page", fail_twice):
            result = self.search("Neoplasm")

        self.assertEqual(len(attempts), 2)
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertNotIn("results", result)

    def test_a_session_keeps_its_implicit_release_when_another_release_activates(self):
        """A session's implicit release stays promised when the active index moves on.

        Switching this session to a different release would mix an answer from a release it never
        selected, while advising a rebuild of the old release sends callers backward. Existing
        coverage tests release pinning generally, not indexed search; this registered search
        boundary requires release_mismatch and advice to restart or begin a new session.
        """
        arguments = {"terminology": "ncit", "query": "Neoplasm", "mode": "semantic"}
        with session_scope(SessionRelease()):
            first = invoke(self.context, "search_concepts", **arguments)
            self.assertEqual(
                first["results"][0]["concept"]["provenance"]["release"]["identifier"],
                "26.06e",
            )
            replacement = inactive_build(
                self.local_index,
                [concept("C9", "Neoplasm in new release", version="26.07e", active=True)],
            )
            self.local_index.activate(replacement.build_id)
            self.evs.release = release("26.07e")
            result = invoke(self.context, "search_concepts", **arguments)

        self.assertEqual(result["error"]["code"], "release_mismatch")
        self.assertEqual(
            result["error"]["details"],
            {"requested": "26.06e", "served": ["26.07e"], "source": "index"},
        )
        message = result["error"]["message"].lower()
        self.assertTrue(
            "restart the search" in message or "start a new session" in message,
            message,
        )

    def test_an_index_behind_evs_guides_the_searcher_to_a_served_release_or_operator(self):
        """Given EVS has advanced beyond the active index, a first-page MCP search explains the
        mismatch.

        Given EVS serves 26.07e while the active index contains 26.06e, when a caller requests
        an indexed first page at 26.07e, then it gets an exact release_mismatch and can either
        retry with the served release or ask the operator to rebuild and activate 26.07e.
        Regression: do not report this index lag as EVS no longer serving the selected release.
        Existing coverage tests a session pinned to an older release after the index moves on,
        not the inverse case where EVS advances ahead of the index. The real interface is the
        registered MCP search_concepts tool, exercised through this fixture's MCP client.
        """
        self.evs.release = release("26.07e")

        is_error, result = self.call(
            "search_concepts", release="26.07e", query="Neoplasm", mode="semantic"
        )

        self.assertTrue(is_error, result)
        error = result["error"]
        self.assertEqual(error["code"], "release_mismatch")
        self.assertEqual(
            error["details"],
            {"requested": "26.07e", "served": ["26.06e"], "source": "index"},
        )
        message = error["message"].lower()
        self.assertNotIn("no longer", message)
        self.assertIn("retry", message)
        self.assertIn("26.06e", message)
        self.assertIn("operator", message)
        self.assertIn("rebuild", message)
        self.assertIn("activate", message)
        self.assertIn("26.07e", message)

    def test_sessionless_cli_search_uses_the_release_activated_while_it_waited(self):
        """A sessionless CLI first page resolves the new release after waiting for its search turn.

        Reusing an unpromised stale per-call pin would wrongly reject an answerable request. The
        former CLI test expected that mismatch; this deterministic CLI boundary now checks the
        replacement release's record and provenance after an Event-coordinated activation.
        """
        provider = self.context.embedding_provider = PausedProvider()
        waiting_for_turn = threading.Event()
        turn = Lock()
        observed_acquires = 0
        acquire_lock = Lock()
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
                self.evs.release = release(replacement_release)
            finally:
                provider.release.set()
            self.assertEqual(len(running.result(WAIT)["results"]), 1)
            status, result, stderr = waiting.result(WAIT)

        self.assertEqual(status, 0, (result, stderr))
        self.assertEqual(result["hits"][0]["concept"]["code"], "C3262")
        self.assertEqual(
            result["hits"][0]["concept"]["preferred_name"], "Neoplasm after activation"
        )
        self.assertEqual(
            result["hits"][0]["concept"]["provenance"]["release"]["identifier"],
            replacement_release,
        )
        self.assertEqual(result["hits"][0]["concept"]["provenance"]["servedBy"], "index")
        self.assertEqual(stderr, "")

    def test_sessionless_cli_search_retries_after_a_different_release_activates(self):
        """A failed first page retries against the release activated during that attempt.

        This checks the CLI's no-release contract at the point a stale engine state is observed:
        it must retry using the currently served release and return that release's indexed result.
        """
        replacement_release = "26.07e"
        replacement = inactive_build(
            self.local_index,
            [concept("C9", "Neoplasm after failed attempt", version=replacement_release)],
        )
        find_page = SemanticIndex.search_page
        attempts = []

        def activate_then_fail_once(index, *args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                self.local_index.activate(replacement.build_id)
                self.evs.release = release(replacement_release)
                raise IndexStateError("The original search snapshot is no longer active")
            return find_page(index, *args, **kwargs)

        with patch.object(SemanticIndex, "search_page", activate_then_fail_once):
            status, result, stderr = self.cli_search_without_release()

        self.assertEqual(status, 0, (result, stderr))
        self.assertEqual(len(attempts), 2)
        hit = result["hits"][0]["concept"]
        self.assertEqual(hit["code"], "C9")
        self.assertEqual(hit["preferred_name"], "Neoplasm after failed attempt")
        self.assertEqual(hit["provenance"]["release"]["identifier"], replacement_release)
        self.assertEqual(hit["provenance"]["servedBy"], "index")
        self.assertEqual(stderr, "")


if __name__ == "__main__":
    unittest.main()
