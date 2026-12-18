"""Operator targets and campaign bounds prevent unintended requests before transport."""

import re
import threading
import unittest
from pathlib import Path

from scripts import benchmark_limits
from scripts.benchmark_limits import Budget, Limits, RunStoppedError, approved_target
from scripts.vocabulary import is_run_stop


class BenchmarkLimitsTest(unittest.TestCase):
    def test_only_known_stops_and_whole_http_error_statuses_are_run_stops(self):
        for value, expected in (
            ("deadline", True),
            ("http_404", True),
            ("http_599", True),
            ("http_4045", False),
            ("http_404x", False),
            ("http_200", False),
            ("unknown", False),
            (404, False),
            (None, False),
            (["deadline"], False),
        ):
            with self.subTest(value=value):
                self.assertIs(is_run_stop(value), expected)

    def test_default_request_bound_is_the_documented_one(self):
        documented = re.search(
            r"Defaults are (\d+) total HTTP requests",
            (Path(__file__).parents[1] / "docs/benchmark.md").read_text(),
        )
        self.assertIsNotNone(documented)
        self.assertEqual(Limits().max_requests, int(documented.group(1)))

    def test_fixture_target_requires_exact_normalized_loopback_origin_and_path(self):
        allowed = ("http://127.0.0.1:80/mcp",)
        self.assertEqual(approved_target("http://127.0.0.1/mcp", allowed), "http://127.0.0.1/mcp")
        for url in (
            "http://127.0.0.1/other",
            "http://[::1]/mcp",
            "http://127.0.0.1:8000/mcp",
        ):
            with (
                self.subTest(url=url),
                self.assertRaisesRegex(ValueError, "exact operator allowlist"),
            ):
                approved_target(url, allowed)

    def test_credentials_queries_fragments_and_ambiguous_paths_are_never_admitted(self):
        for url in (
            "http://user:secret@127.0.0.1/mcp",
            "http://127.0.0.1/mcp?key=secret",
            "http://127.0.0.1/mcp#fragment",
            "http://127.0.0.1/a/../mcp",
            "http://127.0.0.1/%6dcp",
            "http://127.0.0.1/mcp\n",
            "http://127.0.0.1:invalid/mcp",
            "http://127.0.0.1/mcp\\evil",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                approved_target(url, (url,))

    def test_fixture_targets_reject_https_non_loopback_and_hostnames(self):
        url = "http://127.0.0.1:8000/mcp"
        self.assertEqual(approved_target(url, (url,)), url)
        for target in (
            "http://localhost:8000/mcp",
            "http://0.0.0.0:8000/mcp",
            "http://127.0.0.1.evil:8000/mcp",
            "http://10.0.0.1:8000/mcp",
            "https://example.org/mcp",
            "https://127.0.0.1/mcp",
        ):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "loopback"):
                approved_target(target, (target,))

    def test_root_and_ipv6_loopback_targets_normalize_without_loosening_allowlist(self):
        self.assertEqual(
            approved_target("http://127.0.0.1", ("http://127.0.0.1/",)),
            "http://127.0.0.1/",
        )
        self.assertEqual(
            approved_target("http://[::1]:80/mcp", ("http://[::1]/mcp",)),
            "http://[::1]/mcp",
        )
        for url in ("http:///mcp", "http://bad_host/mcp"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                approved_target(url, (url,))

    def test_request_budget_counts_every_admission_including_handshakes(self):
        budget = Budget(Limits(max_requests=2), clock=lambda: 10)
        budget.admit()
        budget.admit()
        with self.assertRaisesRegex(RunStoppedError, "request_budget"):
            budget.admit()
        self.assertEqual(budget.requests, 2)

    def test_deadline_and_cancellation_stop_before_another_request(self):
        now = [0.0]
        cancelled = threading.Event()
        budget = Budget(Limits(seconds=5), cancelled=cancelled, clock=lambda: now[0])
        now[0] = 3
        self.assertEqual(budget.remaining(), 2)
        now[0] = 5
        with self.assertRaisesRegex(RunStoppedError, "deadline"):
            budget.admit()
        cancelled.set()
        with self.assertRaisesRegex(RunStoppedError, "cancelled"):
            budget.remaining()
        self.assertEqual(budget.requests, 0)

    def test_limit_inputs_reject_unbounded_nonfinite_and_boolean_values(self):
        for kwargs in (
            {"max_requests": 0},
            {"max_requests": 1001},
            {"max_requests": True},
            {"seconds": float("inf")},
            {"seconds": float("nan")},
            {"seconds": 0},
            {"seconds": 1201},
            {"timeout": 0},
            {"timeout": 121},
            {"repetitions": 0},
            {"repetitions": 21},
            {"warmups": -1},
            {"warmups": 4},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Limits(**kwargs)

    def test_a_stop_reason_outside_the_vocabulary_is_refused_where_it_is_raised(self):
        for build, value in (
            (RunStoppedError, "typo"),
            (RunStoppedError, "http_399"),
            (RunStoppedError, "http_600"),
            (RunStoppedError, "http_4xx"),
            (benchmark_limits.http_stop, 399),
            (benchmark_limits.http_stop, 600),
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build(value)
        for build, value, reason in (
            (RunStoppedError, "deadline", "deadline"),
            (RunStoppedError, "http_400", "http_400"),
            (RunStoppedError, "http_599", "http_599"),
            (benchmark_limits.http_stop, 400, "http_400"),
            (benchmark_limits.http_stop, 599, "http_599"),
        ):
            with self.subTest(value=value):
                self.assertEqual(str(build(value)), reason)
