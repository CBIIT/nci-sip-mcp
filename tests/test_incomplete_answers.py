"""An answer that the source marks or shows as incomplete is an error, never a normal result."""

import json
from unittest.mock import patch

from fakes import (
    BufferedPolicy,
    FakeResponse,
    Reply,
    ServerTestCase,
    captured,
    cde_row,
    records,
    vm_row,
)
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
                self.assertIn(f"failed for /x: HTTP {status} ", str(error))
                self.assertEqual(len(server.seen), 2)
                self.assertEqual(
                    self.attempts(logs), [(1, status, "http_status"), (2, status, "http_status")]
                )

    def test_the_retry_of_an_unfinished_answer_waits_as_long_as_the_platform_asks(self):
        for path in ("direct", "controlled"):
            for asked, waits in (("7", [7]), ("3600", [])):
                with self.subTest(path=path, asked=asked):
                    script = [Reply(202, b"[]", {"Retry-After": asked}) for _ in range(2)]
                    if path == "direct":
                        client = self.client(self.serve(*script))
                    else:
                        client, _ = self.controlled(*script)
                    slept = []
                    client.sleep = slept.append
                    self.failure(client, UpstreamUnavailableError)
                    self.assertEqual(slept, waits)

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


def _elements(entity, announced, received):
    """A CDE Match body; `announced` None leaves numberOfMatches out."""
    rows = [cde_row(str(number)) for number in range(1, received + 1)]
    result = {"entity": entity, "matches": rows}
    if announced is not None:
        result["numberOfMatches"] = announced
    return {"matchResults": result}


def _meanings(name, announced, received):
    """A vmMatch group; `received` None leaves the matches key out."""
    group = {"name": name}
    if announced is not None:
        group["numberOfMatches"] = announced
    if received is not None:
        group["matches"] = [
            vm_row(itemId=str(number), matchedName="private-upstream-text")
            for number in range(1, received + 1)
        ]
    return group


class CountedAnswerTest(ServerFixture):
    """caDSR's numberOfMatches against the rows it sent, through the MCP client."""

    def matched(self, tool, elements=None, meanings=(), **arguments):
        """The result of `tool`: `elements` answers CDE Match by entity, `meanings` vmMatch."""

        def respond(request, *_args, **_kwargs):
            body = json.loads(request.data)
            if isinstance(body, dict):
                answer = _elements(body["entity"], *elements[body["entity"]])
            else:
                asked = {value["name"] for value in body}
                groups = [_meanings(*group) for group in meanings if group[0] in asked]
                answer = {"matchResults": groups, "apiResponse": {"type": "S"}}
            return FakeResponse(json.dumps(answer).encode())

        with patch("nci_sip_mcp.http_client._open", side_effect=respond):
            return self.session(lambda client: client.call_tool(tool, arguments))

    def body(self, result):
        self.assertFalse(result.is_error, result.content[0].text)
        return result.structured_content

    def entities(self, *cases, limit=10):
        """match_data_elements for (name, announced, received) cases."""
        return self.matched(
            "match_data_elements",
            elements={name: (announced, received) for name, announced, received in cases},
            entities=[{"name": name} for name, _, _ in cases],
            matchLimit=limit,
        )

    def values(self, *groups, asked=None):
        """match_value_meanings, with `groups` in the order the platform sends them."""
        asked = asked or [group[0] for group in groups]
        return self.matched("match_value_meanings", meanings=groups, values=asked)

    def assert_warned(self, warning, *named):
        for fragment in named:
            self.assertIn(fragment, warning)
        # One entry for each input that differs, and none for any other.
        self.assertEqual(warning.count(" announced, "), len(named), warning)
        # True for more rows than announced, too.
        self.assertIn("cannot be confirmed as complete", warning)
        self.assertNotIn("private-", warning)

    def assert_refused(self, result, *, names=None):
        self.assertTrue(result.is_error, result.content[0].text)
        error = result.structured_content["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertNotIn("matches", result.structured_content)
        if names:
            self.assertRegex(error["message"], names)

    def test_data_element_rows_that_differ_from_the_announced_number_come_with_a_warning(self):
        cases = (
            # announced, received, matchLimit, how the warning states the numbers
            (50, 25, 100, "50 announced, 25 received"),
            (25, 1, 2, "25 announced, 1 received"),
            ("005", 2, 10, "5 announced, 2 received"),
            (2, 3, 10, "2 announced, 3 received"),
            ("0", 1, 10, "0 announced, 1 received"),
            (2, 5, 3, "2 announced, 5 received"),
            (1234, 1, 10, "1,234 announced, 1 received"),
            (1000, 1001, 10, "1,000 announced, 1,001 received"),
        )
        for announced, received, limit, stated in cases:
            with self.subTest(announced=announced, received=received, limit=limit):
                body = self.body(self.entities(("private-name", announced, received), limit=limit))
                # The warning counts the rows as received, before the cut to matchLimit.
                self.assertEqual(len(body["matches"]), min(received, limit))
                self.assert_warned(body["warning"], f"entities[0]: {stated}")

    def test_value_meaning_rows_that_differ_from_the_announced_number_come_with_a_warning(self):
        body = self.body(
            self.values(
                ("private-full", "1", 1),
                ("private-fewer", "1200", 2),
                ("private-more", 1, 3),
                ("private-zero", "0", 1),
                # We send vmMatch no limit, so no number of rows explains a larger number.
                ("private-many", "25", 12),
            )
        )
        self.assertEqual(len(body["matches"]), 19)
        self.assert_warned(
            body["warning"],
            "values[1]: 1,200 announced, 2 received",
            "values[2]: 1 announced, 3 received",
            "values[3]: 0 announced, 1 received",
            "values[4]: 25 announced, 12 received",
        )

    def test_a_warning_names_each_differing_entity_by_its_position(self):
        body = self.body(
            self.entities(("private-a", 5, 2), ("private-b", 1, 1), ("private-c", 4, 1))
        )
        self.assert_warned(
            body["warning"],
            "entities[0]: 5 announced, 2 received",
            "entities[2]: 4 announced, 1 received",
        )

    def test_entities_that_share_one_request_are_each_named(self):
        body = self.body(self.entities(("private-q", 3, 1), ("private-q", 3, 1)))
        self.assert_warned(
            body["warning"],
            "entities[0]: 3 announced, 1 received",
            "entities[1]: 3 announced, 1 received",
        )

    def test_two_values_of_one_name_are_named_in_the_order_of_their_groups(self):
        full, short = ("private-same", "1", 1), ("private-same", "4", 1)
        other = ("private-other", "1", 1)
        asked = ["private-same", "private-other", "private-same"]
        for groups, position in (((other, full, short), 2), ((short, other, full), 0)):
            with self.subTest(position=position):

                def respond(request, *_args, groups=groups, **_kwargs):
                    answer = [_meanings(*group) for group in groups]
                    return FakeResponse(json.dumps({"matchResults": answer}).encode())

                with patch("nci_sip_mcp.http_client._open", side_effect=respond):
                    result = self.session(
                        lambda client: client.call_tool("match_value_meanings", {"values": asked})
                    )
                self.assert_warned(
                    self.body(result)["warning"], f"values[{position}]: 4 announced, 1 received"
                )

    def test_data_element_rows_that_agree_with_the_announced_number_carry_no_warning(self):
        cases = (
            # announced, received, matchLimit
            (None, 1, 2),
            (None, 0, 2),
            (0, 0, 2),
            ("0", 0, 2),
            (1, 1, 2),
            ("5", 2, 2),
            (5, 3, 2),
            (5, 5, 2),
            (25, 10, 10),
            ("005", 5, 10),
        )
        for announced, received, limit in cases:
            with self.subTest(announced=announced, received=received, limit=limit):
                body = self.body(self.entities(("Q", announced, received), limit=limit))
                self.assertEqual(len(body["matches"]), min(received, limit))
                self.assertNotIn("warning", body)

    def test_value_meaning_rows_that_agree_with_the_announced_number_carry_no_warning(self):
        cases = (("0", 0), ("0", None), ("1", 1), (1, 1), ("005", 5), (None, 1), (None, 0))
        for announced, received in cases:
            with self.subTest(announced=announced, received=received):
                body = self.body(self.values(("Q", announced, received)))
                self.assertEqual(len(body["matches"]), received or 0)
                self.assertNotIn("warning", body)

    def test_announced_matches_without_a_single_row_are_refused_and_the_number_named(self):
        for announced, named in ((4321, "4,?321"), ("0037", r"\b37\b")):
            with self.subTest(tool="match_data_elements", announced=announced):
                self.assert_refused(self.entities(("Q", announced, 0)), names=named)
        for received in (0, None):
            with self.subTest(tool="match_value_meanings", received=received):
                self.assert_refused(self.values(("Q", "37", received)), names=r"\b37\b")

    def test_announced_matches_are_named_when_the_list_is_absent_or_null(self):
        for fields in ({}, {"matches": None}):
            element = {"matchResults": {"entity": "Q", "numberOfMatches": "37"} | fields}
            group = {"name": "Q", "numberOfMatches": "37"} | fields
            meaning = {"matchResults": [group], "apiResponse": {"type": "S"}}
            for tool, body, arguments in (
                ("match_data_elements", element, {"entities": [{"name": "Q"}]}),
                ("harmonize_data_dictionary", element, {"columns": [{"name": "Q"}]}),
                ("match_value_meanings", meaning, {"values": ["Q"]}),
            ):
                with (
                    self.subTest(tool=tool, fields=fields),
                    patch(
                        "nci_sip_mcp.http_client._open",
                        return_value=FakeResponse(json.dumps(body).encode()),
                    ),
                ):
                    result = self.session(
                        lambda client, tool=tool, arguments=arguments: client.call_tool(
                            tool, arguments
                        )
                    )
                    self.assert_refused(result, names=r"\b37\b")

    def test_an_absent_list_without_an_announced_match_is_still_refused(self):
        for count in ({}, {"numberOfMatches": "0"}):
            body = {"matchResults": {"entity": "Q"} | count}
            with (
                self.subTest(count=count),
                patch(
                    "nci_sip_mcp.http_client._open",
                    return_value=FakeResponse(json.dumps(body).encode()),
                ),
            ):
                result = self.session(
                    lambda client: client.call_tool(
                        "match_data_elements", {"entities": [{"name": "Q"}]}
                    )
                )
                self.assert_refused(result, names="malformed")

    def test_a_number_too_long_to_read_with_no_row_is_refused_as_an_upstream_fault(self):
        self.assert_refused(self.entities(("Q", "9" * 5000, 0)))
        self.assert_refused(self.values(("Q", "9" * 5000, 0)))

    def test_an_announced_number_that_is_no_whole_number_is_refused(self):
        for announced in ("many", "-1", -1, "1.5", 1.5, "", True):
            for received in (0, 1):
                with self.subTest(announced=announced, received=received):
                    self.assert_refused(self.entities(("Q", announced, received)))
                    self.assert_refused(self.values(("Q", announced, received)))

    def harmonized(self, columns, elements, meanings=()):
        return self.matched(
            "harmonize_data_dictionary", elements=elements, meanings=meanings, columns=columns
        )

    def test_a_dictionary_warning_names_the_column_and_the_sample_value(self):
        columns = [
            {"name": "private-first", "sampleValues": ["private-s1"]},
            {"name": "private-second", "sampleValues": ["private-s2", "private-s3"]},
            {"name": "private-third", "sampleValues": ["private-s2"]},
        ]
        elements = {"private-first": (25, 10), "private-second": (3, 1), "private-third": (1, 1)}
        meanings = (("private-s1", "1", 1), ("private-s2", "2", 1), ("private-s3", "1", 2))

        body = self.body(self.harmonized(columns, elements, meanings))

        self.assertEqual([len(column["matches"]) for column in body["columns"]], [10, 1, 1])
        self.assert_warned(
            body["warning"],
            "columns[1]: 3 announced, 1 received",
            "columns[1].sampleValues[0]: 2 announced, 1 received",
            "columns[1].sampleValues[1]: 1 announced, 2 received",
            "columns[2].sampleValues[0]: 2 announced, 1 received",
        )

    def test_the_warning_reaches_the_model_the_audit_record_and_keeps_the_cache_hint(self):
        def answers(announced):
            return (
                ("match_data_elements", lambda: self.entities(("Q", announced, 1))),
                ("match_value_meanings", lambda: self.values(("Q", announced, 1))),
                (
                    "harmonize_data_dictionary",
                    lambda: self.harmonized([{"name": "Q"}], {"Q": (announced, 1)}),
                ),
            )

        for announced, warned in ((3, True), (1, False)):
            for tool, answer in answers(announced):
                with self.subTest(tool=tool, warned=warned), captured() as stream:
                    result = answer()
                    body = self.body(result)
                    self.assertEqual("warning" in body, warned, body)
                    text = json.loads(result.content[0].text)
                    self.assertEqual(text.get("warning"), body.get("warning"))
                    record = records(stream)[-1]
                    self.assertEqual(record["tool"], tool)
                    self.assertEqual("warning" in record, warned, record)
                    self.assertEqual(record.get("warning"), body.get("warning"))
                    self.assertEqual(
                        (result.meta["ttlMs"], result.meta["cacheScope"]), (0, "private")
                    )

    def test_the_matching_tools_declare_an_optional_text_warning(self):
        listed = self.session(lambda client: client.list_tools())
        schemas = {tool.name: tool.output_schema for tool in listed.tools}
        for tool, record in (
            ("match_data_elements", "DataElementMatches"),
            ("match_value_meanings", "ValueMeaningMatches"),
            ("harmonize_data_dictionary", "HarmonizedDictionary"),
        ):
            with self.subTest(tool=tool):
                declared = schemas[tool]["$defs"][record]
                self.assertEqual(declared["properties"].get("warning", {}).get("type"), "string")
                self.assertNotIn("warning", declared["required"])
