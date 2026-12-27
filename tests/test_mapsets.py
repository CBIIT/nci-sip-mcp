"""The EVS catalogue contract at the MCP and upstream HTTP boundaries."""

import asyncio
import json
import logging
import tempfile
from pathlib import Path
from unittest.mock import patch

from mcp.client import Client

from fakes import FakeEVS, Reply, ServerTestCase, concept, release
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context, HashingEmbeddingProvider
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.server import create_mcp
from nci_sip_mcp.traffic_identity import product_user_agent

RECORDING = Path(__file__).parents[1] / "acceptance/fixtures/recorded/evs/mapsets.json"
PATH = "/api/v1/mapset?include=minimal"


class MapsetTest(ServerTestCase):
    def setUp(self):
        # The MCP SDK configures root logging even with application logging patched out.
        root = logging.getLogger()
        self.addCleanup(setattr, root, "handlers", root.handlers[:])
        self.addCleanup(root.setLevel, root.level)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(data_dir=Path(directory.name))
        self.evs = FakeEVS([concept("C3262", "Neoplasm", active=True)])
        self.context = Context(
            self.settings, evs=self.evs, embedding_provider=HashingEmbeddingProvider()
        )

    def session(self, interaction):
        async def run():
            async with Client(create_mcp(self.settings, context=self.context)) as client:
                return await interaction(client)

        with patch("nci_sip_mcp.server.configure_logging"):
            return asyncio.run(run())

    def upstream(self, *answers):
        server = self.serve(*answers)
        self.context.evs = EVSClient(server.url, max_attempts=1, user_agent=product_user_agent())
        return server

    def catalogue(self):
        return self.session(
            lambda client: client.call_tool("list_mapsets", {}, meta={"correlationId": "mapsets"})
        )

    def test_whole_recorded_catalogue_comes_from_one_unpinned_request(self):
        rows = json.loads(RECORDING.read_text())["response"]["body"]
        server = self.upstream(Reply(body=json.dumps(rows).encode()))

        result = self.catalogue()

        self.assertFalse(result.is_error, result.content)
        self.assertEqual(set(result.structured_content), {"mapsets"})
        actual = result.structured_content["mapsets"]
        self.assertEqual(
            [{key: value for key, value in item.items() if key != "provenance"} for item in actual],
            rows,
        )
        self.assertEqual(
            [(path, headers["x-correlation-id"]) for path, headers in server.seen],
            [(PATH, "mapsets")],
        )
        for item, row in zip(actual, rows, strict=True):
            provenance = item["provenance"]
            self.assertEqual(provenance["source"], "evs_rest")
            self.assertEqual(provenance["sourceUri"], server.url + PATH)
            self.assertEqual(provenance["upstream"], row)
            self.assertEqual(provenance["correlationId"], "mapsets")
            self.assertNotIn("release", provenance)

    def test_an_empty_catalogue_is_success_with_origin_not_a_release(self):
        server = self.upstream(Reply(body=b"[]"))

        result = self.catalogue()

        self.assertFalse(result.is_error, result.content)
        self.assertEqual(set(result.structured_content), {"mapsets", "provenance"})
        self.assertEqual(result.structured_content["mapsets"], [])
        provenance = result.structured_content["provenance"]
        self.assertEqual(provenance["sourceUri"], server.url + PATH)
        self.assertNotIn("upstream", provenance)
        self.assertNotIn("release", provenance)

    def test_an_explicit_inactive_flag_is_not_omitted(self):
        row = {"code": "x", "name": "x", "version": "May2026", "active": False}
        self.upstream(Reply(body=json.dumps([row]).encode()))

        result = self.catalogue()

        self.assertFalse(result.is_error, result.content)
        self.assertIs(result.structured_content["mapsets"][0]["active"], False)

    def test_unusable_catalogue_codes_are_preserved_but_cannot_select_an_entry_page(self):
        async def interact(client, row):
            listing = await client.call_tool("list_mapsets", {})
            self.assertFalse(listing.is_error, listing.content)
            (listed,) = listing.structured_content["mapsets"]
            self.assertEqual(listed["code"], row["code"])
            self.assertEqual(listed["provenance"]["upstream"], row)
            return await client.call_tool("list_mapset_entries", {"mapsetCode": listed["code"]})

        for code in ("", ".", ".."):
            row = {"code": code, "name": "Mapset with an unusable code", "version": "June2026"}
            with self.subTest(code=code), patch.object(self.evs, "get_mapsets", return_value=[row]):
                refused = self.session(lambda client, row=row: interact(client, row))
                self.assertTrue(refused.is_error, refused.content)
                self.assertEqual(set(refused.structured_content or {}), {"error"}, refused.content)
                error = refused.structured_content["error"]
                self.assertEqual(
                    (error["code"], error["details"]["parameter"]),
                    ("invalid_request", "mapsetCode"),
                )

    def test_a_failed_or_unusable_listing_is_not_an_empty_success(self):
        complete = {"code": "x", "name": "x", "version": "June2026"}
        bodies = [
            {},
            [dict(complete, name=42)],
            [dict(complete, active="false")],
            [dict(complete, terminology=False)],
            [{"name": "x", "version": "June2026"}],
        ]
        replies = [Reply(503), *(Reply(body=json.dumps(body).encode()) for body in bodies)]
        self.upstream(*replies)

        for reply in replies:
            with self.subTest(status=reply.status, body=reply.body):
                result = self.catalogue()
                self.assertTrue(result.is_error)
                self.assertEqual(set(result.structured_content or {}), {"error"})
                self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")

    def test_a_terminology_404_for_the_catalogue_does_not_name_a_release(self):
        self.upstream(
            Reply(
                404,
                b'{"message":"Terminology not found = ncit_old"}',
                headers={"Content-Type": "application/json"},
            )
        )

        result = self.catalogue()

        self.assertTrue(result.is_error, result.content)
        error = result.structured_content["error"]
        self.assertEqual(error["code"], "upstream_unavailable")
        self.assertEqual(error["details"], {"surface": "evs", "status": 404, "attempts": 1})
        self.assertNotIn("ncit_old", error["message"])

    def test_catalogue_neither_seeds_nor_replaces_a_session_pin(self):
        async def interact(client):
            args = {"terminology": "ncit", "code": "C3262"}
            first = await client.call_tool("list_mapsets", {})
            self.evs.release = release("26.07d")
            self.evs.concepts["C3262"]["version"] = "26.07d"
            pinned = await client.call_tool("get_concept", args)
            self.evs.release = release("26.08d")
            second = await client.call_tool("list_mapsets", {})
            retained = await client.call_tool("get_concept", args)
            return first, pinned, second, retained

        first, pinned, second, retained = self.session(interact)

        for catalogue in (first, second):
            self.assertFalse(catalogue.is_error, catalogue.content)
        for result in (pinned, retained):
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(
                result.structured_content["provenance"]["release"]["identifier"], "26.07d"
            )

    def test_mapset_entries_refuse_a_different_version_without_reading_its_page(self):
        code = "NCIt_to_ChEBI_Mapping"
        row = {
            "mapsetCode": code,
            "sourceCode": "C118886",
            "targetCode": "CHEBI:70958",
            "sourceTerminologyVersion": "26.06e",
        }
        detail = {"code": code, "name": code, "version": "June2026"}
        responses = (detail, {"total": 2, "maps": [row]}, detail | {"version": "July2026"})
        upstream = self.upstream(
            *(Reply(body=json.dumps(response).encode()) for response in responses)
        )

        async def interact(client):
            arguments = {"mapsetCode": code, "limit": 1}
            first = await client.call_tool("list_mapset_entries", arguments)
            self.assertFalse(first.is_error, first.content)
            return first, await client.call_tool(
                "list_mapset_entries",
                arguments | {"cursor": first.structured_content["nextCursor"]},
            )

        first, changed = self.session(interact)
        page = first.structured_content
        self.assertEqual(page["mapsetVersion"], "June2026")
        self.assertEqual(page["totalKnown"], 2)
        self.assertNotIn("truncation", page)
        self.assertEqual(page["entries"][0]["sourceTerminologyVersion"], "26.06e")
        self.assertNotIn("release", page["entries"][0]["provenance"])
        self.assertTrue(changed.is_error, changed.content)
        self.assertEqual(changed.structured_content["error"]["code"], "cursor_expired")
        path = f"/api/v1/mapset/{code}"
        self.assertEqual(
            [url for url, _ in upstream.seen], [path, path + "/maps?fromRecord=0&pageSize=1", path]
        )

    def test_mapset_entries_treat_an_omitted_maps_field_at_exhaustion_as_empty(self):
        self.assert_exhausted({"total": 1})

    def test_mapset_entries_treat_null_maps_at_exhaustion_as_empty(self):
        self.assert_exhausted({"total": 1, "maps": None})

    def assert_exhausted(self, last_page):
        code = "NCIt_to_ChEBI_Mapping"
        detail = {"code": code, "version": "June2026"}
        row = {"mapsetCode": code, "sourceCode": "C118886", "targetCode": "CHEBI:70958"}
        responses = (detail, {"maps": [row]}, detail, last_page)
        self.upstream(*(Reply(body=json.dumps(response).encode()) for response in responses))

        async def interact(client):
            args = {"mapsetCode": code, "limit": 1}
            first = await client.call_tool("list_mapset_entries", args)
            cursor = first.structured_content["nextCursor"]
            invalid = await client.call_tool(
                "list_mapset_entries", args | {"cursor": cursor, "limit": 2}
            )
            terminal = await client.call_tool("list_mapset_entries", args | {"cursor": cursor})
            return first, invalid, terminal

        first, invalid, terminal = self.session(interact)
        self.assertNotIn("totalKnown", first.structured_content)
        self.assertTrue(invalid.is_error)
        self.assertEqual(invalid.structured_content["error"]["details"]["parameter"], "cursor")
        self.assertFalse(terminal.is_error, terminal.content)
        data = terminal.structured_content
        self.assertEqual((data["entries"], data["totalKnown"]), ([], 1))
        self.assertNotIn("nextCursor", data)
        self.assertNotIn("release", data["provenance"])

    def test_mapset_entries_refuse_a_different_detail_code_without_reading_the_page(self):
        code = "NCIt_to_ChEBI_Mapping"
        upstream = self.upstream(
            Reply(body=b'{"code":"another","version":"June2026"}'),
            Reply(body=b'{"total":0}'),
        )

        result = self.session(
            lambda client: client.call_tool("list_mapset_entries", {"mapsetCode": code})
        )

        self.assertTrue(result.is_error, result.content)
        self.assertEqual(set(result.structured_content), {"error"})
        self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
        self.assertEqual([path for path, _ in upstream.seen], [f"/api/v1/mapset/{code}"])

    def test_mapset_entries_fail_closed_on_a_conflicting_or_incomplete_page(self):
        code = "NCIt_to_ChEBI_Mapping"
        answers = (
            {},
            {"total": 1},
            {"total": 1, "maps": [{"mapsetCode": "another"}]},
            {"total": False},
            {"total": 1, "maps": [{}], "parameters": {"fromRecord": 2, "pageSize": 3}},
        )
        self.upstream(
            *(
                Reply(body=json.dumps(row).encode())
                for answer in answers
                for row in ({"code": code, "version": "June2026"}, answer)
            )
        )
        for answer in answers:
            with self.subTest(answer=answer):
                result = self.session(
                    lambda client: client.call_tool("list_mapset_entries", {"mapsetCode": code})
                )
                self.assertTrue(result.is_error)
                self.assertEqual(set(result.structured_content), {"error"})
                self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")

    def test_mapset_entries_defaults_to_200_and_clamps_to_1000(self):
        code = "NCIt_to_ChEBI_Mapping"
        detail = Reply(body=json.dumps({"code": code, "version": "June2026"}).encode())
        empty = Reply(body=b'{"total":0}')
        upstream = self.upstream(detail, empty, detail, empty)

        async def interact(client):
            args = {"mapsetCode": code}
            first = await client.call_tool("list_mapset_entries", args)
            clamped = await client.call_tool("list_mapset_entries", args | {"limit": 1001})
            return first, clamped

        for result in self.session(interact):
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(result.structured_content["entries"], [])
        self.assertEqual(
            [path.partition("?")[2] for path, _ in upstream.seen if "/maps?" in path],
            ["fromRecord=0&pageSize=200", "fromRecord=0&pageSize=1000"],
        )

    def test_mapset_entries_preserve_page_licence_when_entry_has_none(self):
        code = "NCIt_to_ChEBI_Mapping"
        text = "Page licence, as published. "
        detail = {"code": code, "version": "June2026"}
        page = {
            "total": 2,
            "licenseText": text,
            "maps": [
                {"mapsetCode": code, "sourceCode": "C118886"},
                {"mapsetCode": code, "sourceCode": "C83510", "licenseText": "Entry licence. "},
            ],
        }
        self.upstream(*(Reply(body=json.dumps(value).encode()) for value in (detail, page)))

        result = self.session(
            lambda client: client.call_tool("list_mapset_entries", {"mapsetCode": code, "limit": 2})
        )

        self.assertFalse(result.is_error, result.content)
        self.assertEqual(
            [
                entry["provenance"].get("attribution")
                for entry in result.structured_content["entries"]
            ],
            [text, "Entry licence. "],
        )

    def test_mapset_entries_keep_colliding_evs_provenance_in_the_raw_row(self):
        code = "NCIt_to_ChEBI_Mapping"
        detail = {"code": code, "version": "June2026"}
        row = {"mapsetCode": code, "sourceCode": "C118886", "provenance": {"origin": "EVS"}}
        page = {"total": 1, "maps": [row]}
        self.upstream(*(Reply(body=json.dumps(value).encode()) for value in (detail, page)))

        result = self.session(
            lambda client: client.call_tool("list_mapset_entries", {"mapsetCode": code})
        )

        self.assertFalse(result.is_error, result.content)
        (entry,) = result.structured_content["entries"]
        provenance = entry["provenance"]
        self.assertEqual(provenance["source"], "evs_rest")
        self.assertEqual(provenance["upstream"]["entry"], row)

    def test_mapset_entries_refuse_invalid_page_licence_or_boolean_window(self):
        code = "NCIt_to_ChEBI_Mapping"
        detail = {"code": code, "version": "June2026"}
        page = {"total": 1, "maps": [{"mapsetCode": code, "licenseText": "Entry licence."}]}
        variants = (
            {"licenseText": 42},
            {"parameters": {"fromRecord": False, "pageSize": 1}},
            {"parameters": {"fromRecord": 0, "pageSize": True}},
        )
        self.upstream(
            *(
                Reply(body=json.dumps(value).encode())
                for fields in variants
                for value in (detail, page | fields)
            )
        )

        for fields in variants:
            with self.subTest(fields=fields):
                result = self.session(
                    lambda client: client.call_tool(
                        "list_mapset_entries", {"mapsetCode": code, "limit": 1}
                    )
                )
                self.assertTrue(result.is_error, result.content)
                self.assertEqual(set(result.structured_content), {"error"})
                self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
