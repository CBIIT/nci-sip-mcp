"""caDSR list continuations at the real MCP boundary, without live traffic."""

import base64
import json
from copy import deepcopy
from unittest.mock import patch

from fakes import code_map, data_element
from test_server import ServerFixture


def list_cases():
    return (
        ("list_contexts", "list_contexts", {}, "contexts", ["Alpha", "Beta", "Gamma"]),
        (
            "search_data_elements",
            "search_data_elements",
            {"query": "Q"},
            "results",
            [data_element(str(identifier)) for identifier in (101, 102, 103)],
        ),
        (
            "get_code_map",
            "get_crdc_list",
            {},
            "codeMaps",
            [code_map(str(identifier)) for identifier in (101, 102, 103)],
        ),
    )


def upstream_list(operation, rows):
    return {"DataElements": rows} if operation == "search_data_elements" else rows


def old_cursor(operation):
    arguments = {"tool": operation, "limit": 1, "registryRelease": None}
    if operation == "search_data_elements":
        arguments |= {"query": "Q", "mode": "lexical", "filters": {}}
    if operation == "get_code_map":
        arguments |= {"sourceSystem": "CRDC", "targetContext": None, "dataElementId": None}
    record = {"v": 1, "arguments": arguments, "offset": 1}
    return base64.urlsafe_b64encode(json.dumps(record).encode()).decode()


@patch("nci_sip_mcp.server.configure_logging")
class CaDSRListCursorTest(ServerFixture):
    def two_pages(self, operation, method, arguments, before, after):
        async def calls(client):
            first = await client.call_tool(
                operation, arguments | {"limit": 1}, meta={"correlationId": "page-one"}
            )
            self.assertFalse(first.is_error, first.content)
            second = await client.call_tool(
                operation,
                arguments | {"limit": 1, "cursor": first.structured_content["nextCursor"]},
                meta={"correlationId": "page-two"},
            )
            return first, second

        with patch.object(
            self.context.cadsr,
            method,
            side_effect=[upstream_list(operation, before), upstream_list(operation, after)],
        ):
            return self.session(calls)

    def test_changed_list_is_refused_even_when_the_next_offset_still_exists(self, _):
        # Given page one, changing the full applied list must not silently skip or repeat items.
        for operation, method, arguments, key, rows in list_cases():
            added = (
                "Delta"
                if key == "contexts"
                else (data_element("104") if key == "results" else code_map("104"))
            )
            changes = {
                "reordered": [rows[1], rows[0], rows[2]],
                "lengthened": [*rows, added],
                "shortened": rows[:-1],
                "replaced unread identity": [rows[0], rows[1], added],
            }
            if key != "contexts":
                changed_version = deepcopy(rows)
                changed_version[2]["version" if key == "results" else "Version"] = (
                    "2.00000000000000000000000000001"
                )
                changes["changed unread version"] = changed_version
            for change, after in changes.items():
                with self.subTest(operation=operation, change=change):
                    _, second = self.two_pages(operation, method, arguments, rows, after)
                    self.assertTrue(second.is_error, second.content)
                    error = second.structured_content["error"]
                    self.assertEqual(error["code"], "invalid_request")
                    self.assertEqual(error["details"]["parameter"], "cursor")
                    self.assertIn("Restart", error["message"])
                    self.assertNotIn(key, second.structured_content)
                    self.assertNotIn("nextCursor", second.structured_content)

    def test_unchanged_lists_continue_in_order_without_repeats(self, _):
        for operation, method, arguments, key, rows in list_cases():
            with self.subTest(operation=operation):

                async def calls(client, operation=operation, arguments=arguments, rows=rows):
                    pages = []
                    applied = arguments | {"limit": 1}
                    for _ in rows:
                        result = await client.call_tool(operation, applied)
                        self.assertFalse(result.is_error, result.content)
                        pages.append(result.structured_content)
                        applied |= {"cursor": result.structured_content.get("nextCursor")}
                    return pages

                with patch.object(
                    self.context.cadsr, method, return_value=upstream_list(operation, rows)
                ):
                    pages = self.session(calls)
                self.assertEqual([len(page[key]) for page in pages], [1, 1, 1])
                items = [page[key][0] for page in pages]
                if key == "contexts":
                    self.assertEqual([item["name"] for item in items], ["Alpha", "Beta", "Gamma"])
                else:
                    self.assertEqual(
                        [item["dataElement"]["publicId"] for item in items], ["101", "102", "103"]
                    )
                self.assertNotIn("nextCursor", pages[-1])

    def test_item_text_edits_are_served_with_each_pages_own_provenance(self, _):
        # Given stable identities/order, page two must serve its current text, not a snapshot.
        for operation, method, arguments, key, rows in list_cases()[1:]:
            with self.subTest(operation=operation):
                after = deepcopy(rows)
                text_key = "longName" if key == "results" else "CRDC Name"
                after[1][text_key] = "Edited text"
                first, second = self.two_pages(operation, method, arguments, rows, after)
                self.assertFalse(second.is_error, second.content)
                record = second.structured_content[key][0]
                item = record["dataElement"] if key == "results" else record
                self.assertEqual(
                    item["longName" if key == "results" else "crdcName"], "Edited text"
                )
                self.assertEqual(record["dataElement"]["publicId"], "102")
                first_item = first.structured_content[key][0]
                first_provenance = (first_item["dataElement"] if key == "results" else first_item)[
                    "provenance"
                ]
                provenance = item["provenance"]
                self.assertEqual(first_provenance["correlationId"], "page-one")
                self.assertEqual(provenance["correlationId"], "page-two")

    def test_numeric_version_spelling_is_not_a_new_item_identity(self, _):
        for operation, method, arguments, key, rows in list_cases()[1:]:
            for spelling in ("2.0", "0002.000"):
                with self.subTest(operation=operation, spelling=spelling):
                    after = deepcopy(rows)
                    after[1]["version" if key == "results" else "Version"] = spelling
                    _, second = self.two_pages(operation, method, arguments, rows, after)
                    self.assertFalse(second.is_error, second.content)
                    self.assertEqual(
                        second.structured_content[key][0]["dataElement"]["version"], spelling
                    )

    def test_pre_fingerprint_cursors_require_one_restart(self, _):
        # Given a v1 pre-change token, refuse it rather than guessing which list it continued.
        for operation, method, arguments, key, rows in list_cases():
            with self.subTest(operation=operation):
                with patch.object(
                    self.context.cadsr, method, return_value=upstream_list(operation, rows)
                ):
                    result = self.session(
                        lambda client, operation=operation, arguments=arguments: client.call_tool(
                            operation, arguments | {"limit": 1, "cursor": old_cursor(operation)}
                        )
                    )
                self.assertTrue(result.is_error, result.content)
                self.assertEqual(result.structured_content["error"]["code"], "invalid_request")
                self.assertEqual(
                    result.structured_content["error"]["details"]["parameter"], "cursor"
                )
                self.assertIn("Restart", result.structured_content["error"]["message"])
                self.assertNotIn(key, result.structured_content)
