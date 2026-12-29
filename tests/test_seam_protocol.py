"""The cross-domain wire schemas and adapters, exercised through real MCP sessions."""

import asyncio
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from fakes import NCIT, FakeSSIS, concept, element, gdc_map, primary_element, release
from nci_sip_mcp.cli import build_parser
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.traffic_identity import product_user_agent
from test_server import ServerFixture


@patch("nci_sip_mcp.server.configure_logging")
class SeamProtocolTest(ServerFixture):
    def test_recorded_crosswalk_components_return_the_complete_binding(self, _):
        """Recorded component queries retain the full upstream binding; prefixes do not match."""
        path = Path(__file__).parents[1] / "acceptance/fixtures/recorded/cadsr/crdc-list.json"
        rows = json.loads(path.read_text())["response"]["body"]["CRDCDataElements"]
        cases = [
            ("C15388", {("Infusion Nurse", "C15388:C20821")}),
            ("C20821", {("Nurse", "C20821"), ("Infusion Nurse", "C15388:C20821")}),
            ("C20832", {("Clinical Nurse Specialist", "C20832")}),
            ("C1538", set()),
        ]

        async def calls(client):
            return [
                await client.call_tool(
                    "resolve_stored_value",
                    {
                        "conceptCode": code,
                        "commons": "Pediatric Cancer",
                        "dataElementId": "2201713",
                        "release": "26.06e",
                    },
                )
                for code, _expected in cases
            ]

        with patch.object(self.context.cadsr, "get_crdc_list", return_value=rows):
            responses = self.session(calls)
        for (code, expected), response in zip(cases, responses, strict=True):
            with self.subTest(code=code):
                self.assertFalse(response.is_error, response.content)
                data = response.structured_content
                self.assertEqual(
                    {(value["value"], value.get("conceptCode")) for value in data["storedValues"]},
                    expected,
                )
                self.assertEqual(data["evidence"]["coverage"], len(expected))

    def test_unpinned_grounding_keeps_complete_crosswalk_bindings_beside_graph_provenance(self, _):
        path = Path(__file__).parents[1] / "acceptance/fixtures/recorded/cadsr/crdc-list.json"
        rows = json.loads(path.read_text())["response"]["body"]["CRDCDataElements"]
        with (
            patch.object(self.context.cadsr, "get_crdc_list", return_value=rows),
            patch.dict(self.evs.concepts, {"C20821": concept("C20821", active=True)}),
        ):
            for graph_version in ("26.05d", None):
                self.context.ssis = FakeSSIS(self.settings)
                self.context.ssis.elements = [element(123)]
                self.context.ssis.graphs[0].pop("version")
                if graph_version is not None:
                    self.context.ssis.graphs[0]["version"] = graph_version
                with self.subTest(graph_version=graph_version):
                    result = self.session(
                        lambda client: client.call_tool(
                            "ground_value", {"conceptCode": "C20821", "commons": "Pediatric Cancer"}
                        )
                    )
                    self.assertFalse(result.is_error, result.content)
                    data = result.structured_content
                    self.assertEqual(
                        data["concept"]["provenance"]["release"]["identifier"], "26.06e"
                    )
                    self.assertEqual(
                        {(row["value"], row["conceptCode"]) for row in data["storedValues"]},
                        {("Nurse", "C20821"), ("Infusion Nurse", "C15388:C20821")},
                    )
                    self.assertEqual(
                        {
                            row["provenance"]["release"]["identifier"]
                            for row in data["storedValues"]
                        },
                        {"26.06e"},
                    )
                    graph_origins = [data["provenance"], data["dataElements"][0]["provenance"]]
                    for provenance in graph_origins:
                        if graph_version is None:
                            self.assertNotIn("release", provenance)
                        else:
                            self.assertEqual(provenance["release"]["identifier"], graph_version)

    def test_graph_derived_elements_keep_a_name_only_for_one_distinct_label(self, _):
        # Given graph label aggregates, both MCP routes preserve only an unambiguous label.
        self.context.ssis = FakeSSIS(self.settings)
        cases = (
            ([" Unique café \t"], {"publicId": "123", "longName": " Unique café \t"}),
            (["Earlier", "Later"], {"publicId": "123"}),
            (["Repeated", "Repeated"], {"publicId": "123", "longName": "Repeated"}),
        )
        for labels, expected in cases:
            self.context.ssis.elements = [
                element(123) | {"name": min(labels), "labelCount": str(len(set(labels)))}
            ]
            for tool in ("find_data_elements_for_concept", "ground_value"):
                with self.subTest(labels=labels, tool=tool):
                    result = self.session(
                        lambda client, tool=tool: client.call_tool(
                            tool, {"conceptCode": "C3262", "release": "26.06e"}
                        )
                    )
                    self.assertFalse(result.is_error, result.content)
                    (use,) = result.structured_content["dataElements"]
                    self.assertEqual(use["dataElement"], expected)
                    self.assertNotIn("version", use["dataElement"])
                    self.assertEqual(
                        use["provenance"]["upstream"]["graphs"], self.context.ssis.graphs
                    )

    def test_bound_value_without_a_crdc_field_name_is_an_upstream_error(self, _):
        # Given a valid value before an unnamed bound value, neither route returns partial content.
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.elements = [element(123)]
        self.context.ssis.values = [
            {"id": "123", "version": "1", "value": "Tumor", "concept": NCIT + "C3262"}
        ]
        valid = {
            "CDE Public ID": "123",
            "Version": "1",
            "CRDC Name": "diagnosis",
            "Used By": "PDC",
            "permissibleValues": [{"Permissible Value": "Tumor", "Concept Code": "C3262"}],
        }
        for tool in ("resolve_stored_value", "ground_value"):
            for name in ({"CRDC Name": None}, {}):
                unnamed = {key: value for key, value in valid.items() if key != "CRDC Name"}
                with (
                    self.subTest(tool=tool, name=name),
                    patch.object(
                        self.context.cadsr, "get_crdc_list", return_value=[valid, unnamed | name]
                    ),
                ):
                    result = self.session(
                        lambda client, tool=tool: client.call_tool(
                            tool,
                            {"conceptCode": "C3262", "commons": "PDC", "release": "26.06e"},
                        )
                    )
                    self.assertTrue(result.is_error, result.content)
                    data = result.structured_content
                    self.assertEqual(
                        data and data.get("error", {}).get("code"), "upstream_unavailable"
                    )
                    self.assertEqual(data["error"]["details"], {"surface": "cadsr"})
                    self.assertEqual(set(data), {"error"})

    def test_merged_graph_versions_make_only_public_id_associations(self, _):
        """Given a merged CDE node, finding its uses must not assign its values to a version."""
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.elements = [element(2008092, "1")]
        self.context.ssis.values = [
            {"id": "2008092", "version": "1", "value": "Tis", "concept": NCIT + "C3262"}
        ]

        async def call(client):
            return await client.call_tool(
                "find_data_elements_for_concept",
                {"conceptCode": "C3262", "includePermissibleValues": True},
            )

        result = self.session(call)
        self.assertFalse(result.is_error, result.content)
        data = result.structured_content
        self.assertEqual(
            data["dataElements"][0]["dataElement"],
            {"publicId": "2008092", "longName": "Element 2008092"},
        )
        self.assertEqual(data["permissibleValues"][0]["dataElement"], {"publicId": "2008092"})
        self.assertEqual(data["permissibleValues"][0]["value"], "Tis")
        self.assertNotIn("associationScope", data["dataElements"][0])

    def test_unpinned_exact_find_reports_only_the_graph_release_without_evs(self, _):
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.graphs[0]["date"] = "July 03, 2026"
        self.context.ssis.elements = [element(123)]
        self.context.ssis.values = [{"id": "123", "value": "Male", "concept": NCIT + "C3262"}]
        for version in ("26.05d", "26.06e", None):
            with self.subTest(version=version):
                self.context.ssis.graphs[0].pop("version", None)
                if version is not None:
                    self.context.ssis.graphs[0]["version"] = version

                async def call(client):
                    return await client.call_tool(
                        "find_data_elements_for_concept",
                        {"conceptCode": "C3262", "includePermissibleValues": True},
                    )

                result = self.session(call)
                self.assertFalse(result.is_error, result.content)
                expected = [
                    self.context.ssis.graphs[0] | {"date": "2026-07-03"},
                    self.context.ssis.graphs[1],
                ]
                uses = (
                    result.structured_content["dataElements"]
                    + result.structured_content["permissibleValues"]
                )
                self.assertEqual(len(uses), 2)
                for use in uses:
                    provenance = use["provenance"]
                    if version is None:
                        self.assertNotIn("release", provenance)
                    else:
                        self.assertEqual(
                            provenance["release"],
                            {"terminology": "ncit", "identifier": version, "date": "2026-07-03"},
                        )
                    self.assertEqual(provenance["graphs"], expected)
                    self.assertEqual(provenance["upstream"]["graphs"], self.context.ssis.graphs)
        self.assertEqual(self.evs.calls, [])

    def test_empty_unpinned_exact_find_omits_an_unpublished_graph_release(self, _):
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.graphs[0].pop("version")
        result = self.session(
            lambda client: client.call_tool(
                "find_data_elements_for_concept", {"conceptCode": "C3262"}
            )
        )
        self.assertFalse(result.is_error, result.content)
        data = result.structured_content
        self.assertEqual(data["dataElements"], [])
        self.assertNotIn("release", data["provenance"])
        self.assertEqual(data["provenance"]["upstream"]["graphs"], self.context.ssis.graphs)
        self.assertEqual(self.evs.calls, [])

    def test_explicit_graph_release_is_checked_before_exact_graph_rows_are_read(self, _):
        for tool in ("find_data_elements_for_concept", "ground_value"):
            for version, error_code in (
                ("26.06e", None),
                ("26.05d", "release_mismatch"),
                (None, "release_not_available"),
            ):
                self.context.ssis = FakeSSIS(self.settings)
                self.context.ssis.elements = [element(123)]
                self.context.ssis.graphs[0].pop("version")
                if version is not None:
                    self.context.ssis.graphs[0]["version"] = version
                with self.subTest(tool=tool, version=version):
                    result = self.session(
                        lambda client, tool=tool: client.call_tool(
                            tool, {"conceptCode": "C3262", "release": "26.06e"}
                        )
                    )
                    self.assertEqual(result.is_error, error_code is not None, result.content)
                    if error_code is None:
                        self.assertEqual(
                            result.structured_content["dataElements"][0]["dataElement"]["publicId"],
                            "123",
                        )
                    else:
                        error = result.structured_content["error"]
                        self.assertEqual(error["code"], error_code)
                        self.assertEqual(error["details"]["requested"], "26.06e")
                        self.assertEqual(self.context.ssis.calls, [("identities",)])

    def test_grounding_graph_hops_report_graph_release_separately_from_the_evs_concept(self, _):
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.graphs[0]["date"] = "July 03, 2026"
        self.context.ssis.elements = [element(123)]
        self.context.ssis.values = [{"id": "123", "value": "Male", "concept": NCIT + "C3262"}]
        for version in ("26.05d", "26.06e", None):
            self.context.ssis.graphs[0].pop("version", None)
            if version is not None:
                self.context.ssis.graphs[0]["version"] = version
            with self.subTest(version=version):
                result = self.session(
                    lambda client: client.call_tool("ground_value", {"conceptCode": "C3262"})
                )
                self.assertFalse(result.is_error, result.content)
                data = result.structured_content
                self.assertEqual(data["concept"]["provenance"]["release"]["identifier"], "26.06e")
                origins = [
                    data["provenance"],
                    data["dataElements"][0]["provenance"],
                    data["permissibleValues"][0]["provenance"],
                ]
                for provenance in origins:
                    if version is None:
                        self.assertNotIn("release", provenance)
                    else:
                        self.assertEqual(
                            provenance["release"],
                            {"terminology": "ncit", "identifier": version, "date": "2026-07-03"},
                        )

    def test_implicit_expansion_continues_then_rejects_bad_cursors_before_upstream_reads(self, _):
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.elements = [element(123), element(456)]
        arguments = {"conceptCode": "C3262", "expandDescendants": True, "limit": 1}
        first = self.session(
            lambda client: client.call_tool("find_data_elements_for_concept", arguments)
        )
        self.assertFalse(first.is_error, first.content)
        continued = self.session(
            lambda client: client.call_tool(
                "find_data_elements_for_concept",
                arguments | {"cursor": first.structured_content["nextCursor"]},
            )
        )
        self.assertFalse(continued.is_error, continued.content)
        self.assertEqual(
            continued.structured_content["dataElements"][0]["dataElement"]["publicId"], "456"
        )
        self.evs.calls.clear()
        self.context.ssis.calls.clear()
        refused = self.session(
            lambda client: client.call_tool(
                "find_data_elements_for_concept", arguments | {"cursor": "not-a-cursor"}
            )
        )
        self.assertTrue(refused.is_error, refused.content)
        self.assertEqual(refused.structured_content["error"]["code"], "invalid_request")
        self.assertEqual(refused.structured_content["error"]["details"]["parameter"], "cursor")
        self.assertEqual(self.evs.calls, [])
        self.assertEqual(self.context.ssis.calls, [])

    def test_implicit_expansion_does_not_repeat_the_join_after_its_release_changes(self, _):
        ssis = FakeSSIS(self.settings)
        self.context.ssis = ssis
        ssis.elements = [element(123), element(456)]
        args = {"conceptCode": "C3262", "expandDescendants": True, "limit": 1}
        failed, first = self.call("find_data_elements_for_concept", **args)
        self.assertFalse(failed, first)
        self.evs.release = release("26.07d")
        ssis.graphs[0]["version"] = "26.07d"
        ssis.calls.clear()

        failed, refused = self.call(
            "find_data_elements_for_concept", **args, cursor=first["nextCursor"]
        )

        self.assertTrue(failed, refused)
        self.assertEqual(refused["error"]["code"], "invalid_request")
        self.assertEqual(refused["error"]["details"]["parameter"], "cursor")
        self.assertNotIn("elements", [call[0] for call in ssis.calls])

    def test_all_four_tools_serialize_their_real_records_and_cache_policies(self, _):
        self.context.ssis = FakeSSIS(self.settings)
        self.context.ssis.elements = [element(123)]
        listing = '<pre><a href="releasedCDEsXML-OD.zip">export</a> 2026-06-05 12:30\n</pre>'

        async def calls(client):
            return await asyncio.gather(
                client.call_tool("find_data_elements_for_concept", {"conceptCode": "C3262"}),
                client.call_tool(
                    "get_concept_for_permissible_value", {"dataElementId": "123", "value": "Male"}
                ),
                client.call_tool(
                    "resolve_stored_value",
                    {"conceptCode": "C3262", "commons": "PDC", "release": "26.06e"},
                ),
                client.call_tool("get_release_alignment", {}),
            )

        with (
            patch.object(
                self.context.cadsr,
                "get_data_element",
                return_value=primary_element(
                    value="Male",
                    publicId="123",
                    codes=[
                        {
                            "conceptCode": "C3262",
                            "evsSource": "NCI_CONCEPT_CODE",
                            "primaryIndicator": "Yes",
                        }
                    ],
                ),
            ),
            patch.object(self.context.cadsr, "get_crdc_list", return_value=[]),
            patch.object(self.context.cadsr.export_http, "get_text", return_value=listing),
        ):
            uses, concept, stored, alignment = self.session(calls)
        for result in (uses, concept, stored, alignment):
            self.assertFalse(result.is_error, result.content)
        self.assertEqual(
            uses.structured_content["dataElements"][0]["dataElement"]["publicId"], "123"
        )
        self.assertEqual(concept.structured_content["code"], "C3262")
        self.assertEqual(stored.structured_content["confidence"], "none")
        self.assertEqual(alignment.structured_content["intervalDays"], 28)
        self.assertEqual((uses.meta["ttlMs"], concept.meta["cacheScope"]), (0, "private"))
        self.assertEqual((stored.meta["ttlMs"], stored.meta["cacheScope"]), (3_600_000, "public"))
        self.assertEqual((alignment.meta["ttlMs"], alignment.meta["cacheScope"]), (0, "public"))

    def test_cli_preserves_value_text_and_exposes_shared_paging_flags(self, _):
        parser = build_parser()
        value = parser.parse_args(
            [
                "get-concept-for-permissible-value",
                "--data-element-id",
                "123",
                "--value",
                " Male ",
                "--version",
                "4.0",
            ]
        )
        self.assertEqual((value.dataElementId, value.value), ("123", " Male "))
        self.assertEqual(value.version, "4.0")
        uses = parser.parse_args(
            [
                "find-data-elements-for-concept",
                "C3262",
                "--include-permissible-values",
                "--limit",
                "2",
            ]
        )
        self.assertEqual(
            (uses.conceptCode, uses.includePermissibleValues, uses.limit), ("C3262", True, 2)
        )


@patch("nci_sip_mcp.server.configure_logging")
class CrossDomainRecordSchemaTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.context.ssis = FakeSSIS(self.settings)

    def validated(self, name, arguments):
        async def interaction(client):
            return await client.list_tools(), await client.call_tool(name, arguments)

        listing, response = self.session(interaction)
        self.assertFalse(response.is_error, response.content)
        tool = next(tool for tool in listing.tools if tool.name == name)
        validator = Draft202012Validator(tool.output_schema)
        data = response.structured_content
        validator.validate(data)
        return validator, data

    def rejects_missing(self, validator, data, paths):
        for path in paths:
            with self.subTest(path=path):
                broken = deepcopy(data)
                parent = broken
                for key in path[:-1]:
                    parent = parent[key]
                del parent[path[-1]]
                self.assertFalse(validator.is_valid(broken))

    def rejects_types(self, validator, data, cases):
        for path, value in cases:
            with self.subTest(path=path, value=value):
                broken = deepcopy(data)
                parent = broken
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = value
                self.assertFalse(validator.is_valid(broken))

    def test_graph_release_is_optional_without_weakening_the_evs_concept_schema(self, _):
        self.context.ssis.elements = [element(123)]
        self.context.ssis.values = [{"id": "123", "value": "Male", "concept": NCIT + "C3262"}]
        validator, data = self.validated("ground_value", {"conceptCode": "C3262"})
        for path in (
            ("provenance",),
            ("dataElements", 0, "provenance"),
            ("permissibleValues", 0, "provenance"),
        ):
            with self.subTest(path=path):
                omitted = deepcopy(data)
                parent = omitted
                for key in path:
                    parent = parent[key]
                del parent["release"]
                self.assertTrue(validator.is_valid(omitted))
                self.rejects_types(
                    validator,
                    data,
                    [((*path, "release"), None), ((*path, "release"), {"terminology": "ncit"})],
                )
        self.rejects_missing(validator, data, [("concept", "provenance", "release")])

    def test_value_uses_and_required_provenance_survive_the_public_schema(self, _):
        self.context.ssis.elements = [element(123)]
        self.context.ssis.values = [
            {"id": "123", "version": "1", "value": " Male \t", "concept": NCIT + "C3262"}
        ]
        validator, data = self.validated(
            "find_data_elements_for_concept",
            {"conceptCode": "C3262", "includePermissibleValues": True},
        )
        self.assertEqual(data["permissibleValues"][0]["value"], " Male \t")
        self.assertEqual(data["permissibleValues"][0]["conceptCode"], "C3262")
        self.assertEqual(data["permissibleValues"][0]["conceptTerminology"], "ncit")
        self.rejects_missing(
            validator,
            data,
            [("truncation",), ("dataElements", 0, "provenance"), ("permissibleValues", 0, "value")],
        )
        self.rejects_types(
            validator, data, [(("permissibleValues", 0, "dataElement", "publicId"), 123)]
        )

    def test_graph_roles_and_codes_are_required_with_optional_integer_order(self, _):
        # Given graph role evidence, the advertised MCP schema rejects incomplete assertions.
        self.context.ssis.elements = [element(123)]
        validator, data = self.validated("find_data_elements_for_concept", {"conceptCode": "C1"})
        self.assertEqual(
            data["dataElements"][0]["roles"],
            [{"role": "objectClass", "conceptCode": "C1", "displayOrder": 0}],
        )
        self.rejects_missing(
            validator,
            data,
            [
                ("dataElements", 0, "roles"),
                ("dataElements", 0, "roles", 0, "conceptCode"),
                ("dataElements", 0, "roles", 0, "role"),
            ],
        )
        self.rejects_types(
            validator,
            data,
            [
                (("dataElements", 0, "roles", 0, "role"), "representationTerm"),
                (("dataElements", 0, "roles", 0, "displayOrder"), "0"),
            ],
        )
        row = element(123)
        row["roles"] = row["roles"].rpartition("|")[0] + "|"
        self.context.ssis.elements = [row]
        _, without_order = self.validated("find_data_elements_for_concept", {"conceptCode": "C1"})
        self.assertEqual(
            without_order["dataElements"][0]["roles"],
            [{"role": "objectClass", "conceptCode": "C1"}],
        )

    def test_permissible_value_identity_is_required_in_the_concept_output(self, _):
        with patch.object(
            self.context.cadsr,
            "get_data_element",
            return_value=primary_element(
                value="Male",
                publicId="123",
                codes=[
                    {
                        "conceptCode": "C3262",
                        "evsSource": "NCI_CONCEPT_CODE",
                        "primaryIndicator": "Yes",
                    }
                ],
            ),
        ):
            validator, data = self.validated(
                "get_concept_for_permissible_value", {"dataElementId": "123", "value": "Male"}
            )
        self.assertEqual(data["permissibleValue"]["value"], "Male")
        self.assertEqual(data["provenance"]["servedBy"], "live")
        self.assertEqual(
            data["provenance"]["sourceUri"],
            self.evs.uri("/api/v1/concept/ncit_26.06e/C3262"),
        )
        self.rejects_missing(validator, data, [("permissibleValue",)])

    def test_gdc_hit_and_evidence_have_strict_mapset_source_records(self, _):
        self.context.evs = EVSClient("https://evs.test", user_agent=product_user_agent())
        with patch.object(
            self.context.evs,
            "_get_json",
            side_effect=[
                self.evs.get_terminologies(),
                {"code": "NCIt_Maps_To_GDC", "version": "26.06e", "licenseText": "Mapset licence"},
                [gdc_map("C3262")],
            ],
        ):
            validator, data = self.validated(
                "resolve_stored_value",
                {"conceptCode": "C3262", "commons": "GDC", "release": "26.06e"},
            )
        self.assertEqual(data["confidence"], "asserted")
        self.assertEqual(data["storedValues"][0]["source"]["version"], "26.06e")
        provenance = data["storedValues"][0]["provenance"]
        self.assertEqual(provenance["attribution"], "Mapset licence")
        self.assertEqual(
            provenance["release"],
            {"terminology": "ncit", "identifier": "26.06e", "date": "2026-06-29"},
        )
        self.assertNotIn("conceptCode", data["storedValues"][0])
        self.assertEqual(data["evidence"]["sources"], [data["storedValues"][0]["source"]])
        self.rejects_missing(
            validator,
            data,
            [("storedValues", 0, "source"), ("storedValues", 0, "source", "version")],
        )
        self.rejects_types(
            validator,
            data,
            [
                (("confidence",), "probable"),
                (("storedValues", 0, "source", "version"), 26),
                (("evidence", "sources"), ["mapset"]),
                (("evidence", "valueLevelBinding"), "yes"),
                (("evidence", "coverage"), "1"),
            ],
        )

    def test_crdc_hit_and_evidence_have_strict_crosswalk_source_records(self, _):
        row = {
            "CDE Public ID": "123",
            "Version": "2",
            "CRDC Name": "diagnosis",
            "Used By": "PDC",
            "permissibleValues": [{"Permissible Value": "Tumor", "Concept Code": "C3262"}],
        }
        with patch.object(self.context.cadsr, "get_crdc_list", return_value=[row]):
            validator, data = self.validated(
                "resolve_stored_value", {"conceptCode": "C3262", "commons": "PDC"}
            )
        self.assertEqual(data["confidence"], "asserted")
        self.assertEqual(data["storedValues"][0]["source"]["crosswalk"], "CRDC")
        self.assertEqual(data["storedValues"][0].get("conceptCode"), "C3262")
        self.assertEqual(data["evidence"]["sources"], [data["storedValues"][0]["source"]])
        self.rejects_missing(
            validator,
            data,
            [("storedValues", 0, "source", "crosswalk"), ("storedValues", 0, "conceptCode")],
        )
        self.rejects_types(
            validator,
            data,
            [
                (("storedValues", 0, "source", "crosswalk"), 7),
                (("storedValues", 0, "conceptCode"), 7),
            ],
        )

    def test_cross_domain_terminology_input_is_advertised_as_ncit_only(self, _):
        listing = self.session(lambda client: client.list_tools())
        tool = next(tool for tool in listing.tools if tool.name == "find_data_elements_for_concept")
        declaration = tool.input_schema["properties"]["terminology"]
        self.assertEqual(declaration.get("enum", [declaration.get("const")]), ["ncit"])

    def test_stored_value_and_alignment_cli_commands_keep_their_public_flags(self, _):
        parser = build_parser()
        stored = parser.parse_args(["resolve-stored-value", "C3262", "GDC", "--release", "26.06e"])
        self.assertEqual(
            (stored.conceptCode, stored.commons, stored.release), ("C3262", "GDC", "26.06e")
        )
        alignment = parser.parse_args(["get-release-alignment", "--max-interval-days", "0"])
        self.assertEqual(alignment.maxIntervalDays, 0)
