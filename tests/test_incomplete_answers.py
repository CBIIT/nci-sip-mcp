"""An answer that the source marks or shows as incomplete is an error, never a normal result."""

import json
from unittest.mock import patch

from fakes import BufferedPolicy, FakeResponse, Reply, ServerTestCase, cde_row, vm_row
from nci_sip_mcp.http_client import UpstreamUnavailableError
from test_server import ServerFixture


class IncompleteStatusTest(ServerTestCase):
    def test_a_success_status_that_means_an_unfinished_answer_is_refused(self):
        for status in (202, 206):
            with self.subTest(status=status):
                client = self.client(self.serve(Reply(status, b"[]")), max_attempts=1)
                error = self.failure(client, UpstreamUnavailableError)
                self.assertEqual(error.details["status"], status)

    def controlled(self, *script):
        """A client whose exchanges run through a request policy, and its server."""
        server = self.serve(*script)
        policy = BufferedPolicy(server.url + "/x")
        return self.client(server, request_policy=policy), server

    def attempts(self, logs):
        rows = [json.loads(record.getMessage()) for record in logs.records]
        return [
            (row["attempt"], row["status"], row["failure"])
            for row in rows
            if row["event"] == "upstream_request"
        ]

    def test_a_controlled_read_of_an_unfinished_answer_is_tried_once_more_and_refused(self):
        for status in (202, 206):
            with self.subTest(status=status):
                client, server = self.controlled(Reply(status, b"[]"), Reply(status, b"[]"))
                with self.assertLogs("nci_sip_mcp", level="DEBUG") as logs:
                    error = self.failure(client, UpstreamUnavailableError)
                self.assertEqual(error.details["status"], status)
                self.assertEqual(len(server.seen), 2)
                self.assertEqual(
                    self.attempts(logs), [(1, status, "http_status"), (2, status, "http_status")]
                )

    def test_a_controlled_read_returns_the_complete_answer_of_its_retry(self):
        client, server = self.controlled(Reply(202, b"[]"))
        self.assertEqual(client.get_json("/x"), {"ok": True})
        self.assertEqual(len(server.seen), 2)

    def test_a_controlled_post_with_an_unfinished_answer_is_refused_and_not_repeated(self):
        for status in (202, 206):
            with self.subTest(status=status):
                client, server = self.controlled(Reply(status, b"[]"))
                with (
                    self.assertLogs("nci_sip_mcp", level="DEBUG") as logs,
                    self.assertRaises(UpstreamUnavailableError) as raised,
                ):
                    client.post_json("/x", {})
                self.assertEqual(raised.exception.details["status"], status)
                self.assertEqual(len(server.seen), 1)
                self.assertEqual(self.attempts(logs), [(1, status, "http_status")])

    def test_an_answer_passed_on_by_a_proxy_is_still_accepted(self):
        client = self.client(self.serve(Reply(203, b'{"ok": true}')), max_attempts=1)
        self.assertEqual(client.get_json("/x"), {"ok": True})


class IncompleteContentTest(ServerFixture):
    def answer(self, payload, tool, **arguments):
        response = FakeResponse(json.dumps(payload).encode())
        with patch("nci_sip_mcp.http_client._open", return_value=response):
            return self.call(tool, **arguments)

    def assert_incomplete(self, answer):
        failed, body = answer
        self.assertTrue(failed, body)
        self.assertEqual(body["error"]["code"], "upstream_unavailable")

    def test_value_matches_must_be_as_many_as_announced(self):
        def match(announced, rows):
            group = {"name": "male", "numberOfMatches": announced, "matches": rows}
            payload = {"matchResults": [group], "apiResponse": {"type": "S"}}
            return self.answer(payload, "match_value_meanings", values=["male"])

        row = vm_row(matchedName="male")
        for announced, rows in (("5", []), ("5", [row]), ("0", [row]), ("many", [row])):
            with self.subTest(announced=announced, sent=len(rows)):
                self.assert_incomplete(match(announced, rows))
        for announced, rows in (("0", []), ("1", [row]), (1, [row])):
            with self.subTest(announced=announced, sent=len(rows)):
                failed, body = match(announced, rows)
                self.assertFalse(failed, body)
                self.assertEqual(len(body["matches"]), len(rows))

    def test_element_matches_may_be_fewer_than_announced_only_at_the_match_limit(self):
        def match(announced, sent):
            rows = [cde_row(str(number)) for number in range(1, sent + 1)]
            result = {"entity": "sex", "numberOfMatches": announced, "matches": rows}
            return self.answer(
                {"matchResults": result},
                "match_data_elements",
                entities=[{"name": "sex"}],
                matchLimit=2,
            )

        for announced, sent in ((5, 0), ("5", 0), (5, 1), (1, 0), ("many", 1), ("9" * 5000, 0)):
            with self.subTest(announced=announced, sent=sent):
                self.assert_incomplete(match(announced, sent))
        for announced, sent in ((0, 0), ("0", 0), (1, 1), (5, 2), ("5", 2)):
            with self.subTest(announced=announced, sent=sent):
                failed, body = match(announced, sent)
                self.assertFalse(failed, body)
                self.assertEqual(len(body["matches"]), sent)
