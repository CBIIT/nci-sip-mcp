import json
from unittest.mock import patch

from jsonschema import Draft202012Validator

from fakes import captured, concept, records
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evs_client import FakeResponse, http_error
from test_server import ServerFixture


class SubsetsMappingsTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.mapping = {
            "targetCode": " X/1 ",
            "targetTerminology": "Other Target",
            "targetName": " Raw name ",
            "type": "Related To",
        }
        self.subset = {"type": "Concept_In_Subset", "relatedCode": "C2", "relatedName": "Second"}
        self.raw = concept("C1", active=True, associations=[self.subset], maps=[self.mapping])
        self.context.evs = EVSClient(
            "https://example.invalid", max_attempts=1, user_agent=product_user_agent()
        )

    def invoke_tool(self, kind, **arguments):
        return invoke(
            self.context,
            f"get_concept_{kind}",
            **({"terminology": "ncit", "release": "26.06e", "code": "C1"} | arguments),
        )

    def reply(self, kind, **arguments):
        with patch(
            "nci_sip_mcp.http_client._open",
            return_value=FakeResponse(json.dumps(self.raw).encode()),
        ) as opened:
            result = self.invoke_tool(kind, **arguments)
        return result, opened

    def test_subsets_select_exact_type_in_order_including_computed_associations(self):
        self.raw["associations"] = [
            self.subset | {"type": "Other"},
            self.subset | {"code": "A8", "relatedCode": "C3", "relatedName": " Third "},
            self.subset,
            self.subset | {"type": "concept_in_subset"},
        ]
        result, opened = self.reply("subsets")
        self.assertEqual(
            [
                {key: value for key, value in row.items() if key != "provenance"}
                for row in result["subsets"]
            ],
            [
                {"code": "C3", "terminology": "ncit", "name": " Third "},
                {"code": "C2", "terminology": "ncit", "name": "Second"},
            ],
        )
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(
            opened.call_args.args[0].full_url,
            "https://example.invalid/api/v1/concept/ncit_26.06e/C1?include=minimal%2Cassociations",
        )
        self.assertEqual(result["subsets"][0]["provenance"]["release"]["identifier"], "26.06e")
        self.assertNotIn("provenance", result)

    def test_mapping_values_order_and_optional_target_version_survive_closed_projection(self):
        second = self.mapping | {
            "targetCode": "two",
            "targetTermType": " PT ",
            "targetTerminologyVersion": "v2",
        }
        self.raw["maps"] = [second | {"extra": "drop"}, self.mapping]
        result, opened = self.reply("mappings")
        self.assertEqual(
            [
                {key: value for key, value in row.items() if key != "provenance"}
                for row in result["mappings"]
            ],
            [second, self.mapping],
        )
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(
            opened.call_args.args[0].full_url,
            "https://example.invalid/api/v1/concept/ncit_26.06e/C1?include=minimal%2Cmaps",
        )
        self.assertEqual(result["mappings"][0]["provenance"]["release"]["identifier"], "26.06e")
        self.assertNotIn("provenance", result)

    def test_null_empty_and_absent_optional_mapping_fields_are_omitted(self):
        for value in (None, ""):
            with self.subTest(value=value):
                self.raw["maps"] = [
                    self.mapping | {"targetTermType": value, "targetTerminologyVersion": value}
                ]
                result, _ = self.reply("mappings")
                self.assertNotIn("targetTermType", result["mappings"][0])
                self.assertNotIn("targetTerminologyVersion", result["mappings"][0])

    def test_target_filter_is_exact_and_empty_result_has_source_provenance(self):
        self.raw["maps"].append(self.mapping | {"targetTerminology": "other target"})
        for label, count in (
            ("Other Target", 1),
            ("other target", 1),
            ("OTHER TARGET", 0),
            ("", 0),
        ):
            with self.subTest(label=label):
                result, _ = self.reply("mappings", targetTerminology=label)
                self.assertEqual(len(result["mappings"]), count)
                self.assertTrue(
                    all(row["targetTerminology"] == label for row in result["mappings"])
                )
                source = result["mappings"][0] if count else result
                self.assertEqual(source["provenance"]["release"]["identifier"], "26.06e")

    def test_only_maps_from_the_requested_concept_and_release_are_its_mappings(self):
        compact = self.mapping | {"sourceCode": "C1", "sourceTerminologyVersion": "26.06e"}
        own = compact | {"source": "ncit", "target": "ICD10"}
        inward = self.mapping | {"sourceCode": "9260/3", "targetCode": "C1"}
        named = inward | {"source": "icd10", "target": "ncit"}
        # The other terminology may use the same code for a concept of its own.
        same_code = named | {"sourceCode": "C1"}
        self.raw["maps"] = [inward, named, same_code, own, compact | {"sourceCode": None}]
        result, _ = self.reply("mappings")
        self.assertIn("mappings", result, result)
        self.assertEqual([row["targetCode"] for row in result["mappings"]], [" X/1 "] * 2)
        for fields, expected in (
            ({"sourceCode": "C2"}, "upstream_unavailable"),
            ({"source": "icd10"}, "upstream_unavailable"),
            ({"sourceCode": "C2", "target": "mdr", "targetCode": "C1"}, "upstream_unavailable"),
            ({"sourceTerminologyVersion": "26.05e"}, "release_mismatch"),
        ):
            with self.subTest(fields=fields):
                self.raw["maps"] = [own, own | fields]
                result, _ = self.reply("mappings")
                self.assertEqual(set(result), {"error"})
                self.assertEqual(result["error"]["code"], expected)

    def test_a_map_of_another_ncit_concept_or_a_gdc_map_is_refused_and_not_left_out(self):
        inward = self.mapping | {"targetCode": "C1", "sourceCode": "C2"}
        for row in (
            inward | {"source": "ncit"},
            inward | {"source": "NCIt", "target": "ncit"},
            inward | {"targetTerminology": "GDC"},
            inward | {"targetTerminology": "GDC", "sourceCode": "9260/3", "source": "icd10"},
        ):
            with self.subTest(row=row):
                self.raw["maps"] = [self.mapping, row]
                result, _ = self.reply("mappings")
                self.assertEqual(set(result), {"error"})
                self.assertEqual(result["error"]["code"], "upstream_unavailable")

    def test_a_compact_map_to_a_target_with_the_code_of_the_concept_is_kept(self):
        for label in ("GDC", "Other Target"):
            with self.subTest(label=label):
                own = self.mapping | {"targetCode": "C1", "targetTerminology": label}
                # A blank source names no other concept, like an absent one.
                self.raw["maps"] = [own, own | {"source": ""}, own | {"sourceCode": ""}]
                result, _ = self.reply("mappings")
                self.assertEqual([row["targetCode"] for row in result["mappings"]], ["C1"] * 3)

    def test_the_label_of_the_source_terminology_does_not_decide_whose_map_it_is(self):
        # Recorded EVS maps of one NCIt concept spell the label in the first two ways.
        for label in ("NCI Thesaurus", "NCI_Thesaurus", "NCIt"):
            with self.subTest(label=label):
                self.raw["maps"] = [
                    self.mapping
                    | {"source": "ncit", "sourceCode": "C1", "sourceTerminology": label}
                ]
                result, _ = self.reply("mappings")
                self.assertEqual([row["targetCode"] for row in result["mappings"]], [" X/1 "])

    def test_missing_required_fields_fail_instead_of_skipping_even_a_filtered_map(self):
        for field in self.mapping:
            with self.subTest(field=field):
                self.raw["maps"] = [
                    {key: value for key, value in self.mapping.items() if key != field}
                ]
                result, _ = self.reply("mappings", targetTerminology="does not match")
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn("mappings", result)
        self.raw["maps"] = [self.mapping]
        for field in ("relatedCode", "relatedName", "type"):
            with self.subTest(kind="subsets", field=field):
                self.raw["associations"] = [
                    {key: value for key, value in self.subset.items() if key != field}
                ]
                result, _ = self.reply("subsets")
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn("subsets", result)

    def test_a_null_list_is_empty_like_a_missing_one(self):
        for kind, section in (("subsets", "associations"), ("mappings", "maps")):
            with self.subTest(kind=kind):
                self.raw.pop(section, None)
                missing, _ = self.reply(kind)
                self.raw[section] = None
                null, _ = self.reply(kind)
                self.assertEqual((missing[kind], null[kind]), ([], []))
                self.assertIn("provenance", null)

    def test_bad_list_or_member_is_an_error_not_empty_or_partial(self):
        for kind, section in (("subsets", "associations"), ("mappings", "maps")):
            for value in ({}, "", False, 0, [None], ["bad"]):
                with self.subTest(kind=kind, value=value):
                    self.raw[section] = value
                    result, _ = self.reply(kind)
                    self.assertEqual(result["error"]["code"], "upstream_unavailable")
                    self.assertNotIn(kind, result)

    def test_malformed_required_and_optional_values_are_errors(self):
        for fields in (
            {"targetCode": ""},
            {"targetName": 1},
            {"targetTermType": []},
            {"targetTerminologyVersion": 1},
        ):
            with self.subTest(fields=fields):
                self.raw["maps"] = [self.mapping | fields]
                result, _ = self.reply("mappings")
                self.assertEqual(result["error"]["code"], "upstream_unavailable")

    def test_absent_or_empty_lists_are_attributed_empty_results(self):
        self.raw["licenseText"] = "Upstream licence"
        for kind, section in (("subsets", "associations"), ("mappings", "maps")):
            for present in (True, False):
                with self.subTest(kind=kind, present=present):
                    self.raw[section] = []
                    if not present:
                        del self.raw[section]
                    result, _ = self.reply(kind)
                    self.assertEqual(result[kind], [])
                    self.assertEqual(result["provenance"]["attribution"], "Upstream licence")

    def test_attribution_comes_only_from_upstream_and_credentials_use_existing_client(self):
        self.context.evs = EVSClient(
            "https://example.invalid",
            license_key="test-only",
            max_attempts=1,
            user_agent=product_user_agent(),
        )
        self.raw["licenseText"] = "Source licence"
        self.raw["maps"][0]["licenseText"] = "Map licence"
        result, opened = self.reply("mappings")
        self.assertEqual(result["mappings"][0]["provenance"]["attribution"], "Map licence")
        self.assertEqual(
            opened.call_args.args[0].get_header("X-evsrestapi-license-key"), "test-only"
        )
        result, _ = self.reply("subsets")
        self.assertEqual(result["subsets"][0]["provenance"]["attribution"], "Source licence")
        del self.raw["licenseText"]
        result, _ = self.reply("subsets")
        self.assertNotIn("attribution", result["subsets"][0]["provenance"])

    def test_licence_text_of_another_type_is_rejected_not_passed_on(self):
        for kind in ("subsets", "mappings"):
            for licence in (7, {"unexpected": "object"}):
                with self.subTest(kind=kind, licence=licence):
                    self.raw["licenseText"] = licence
                    result, _ = self.reply(kind)
                    self.assertEqual(result["error"]["code"], "upstream_unavailable")
                    self.assertEqual(result["error"]["details"]["surface"], "evs")

    def test_wrong_identity_or_release_fails_closed(self):
        original = self.raw
        for fields, expected in (
            ({"code": "C9"}, "upstream_unavailable"),
            ({"terminology": "other"}, "upstream_unavailable"),
            ({"version": "other"}, "release_mismatch"),
        ):
            for kind in ("subsets", "mappings"):
                with self.subTest(fields=fields, kind=kind):
                    self.raw = original | fields
                    result, _ = self.reply(kind)
                    self.assertEqual(result["error"]["code"], expected)

    def test_invalid_code_is_rejected_before_network(self):
        for kind in ("subsets", "mappings"):
            with self.subTest(kind=kind), patch("nci_sip_mcp.http_client._open") as opened:
                result = self.invoke_tool(kind, code="C0")
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(opened.call_count, 0)

    def test_target_label_is_plain_in_the_completion_audit(self):
        with captured() as stream:
            result, _ = self.reply("mappings", targetTerminology="Other Target")
        self.assertEqual(len(result["mappings"]), 1)
        self.assertEqual(records(stream)[0]["parameters"]["targetTerminology"], "Other Target")

    def test_upstream_errors_are_never_empty_results(self):
        for kind in ("subsets", "mappings"):
            with (
                self.subTest(kind=kind),
                patch(
                    "nci_sip_mcp.http_client._open",
                    side_effect=http_error(503, b'{"message":"Unavailable"}'),
                ),
            ):
                result = self.invoke_tool(kind)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn(kind, result)

    def test_protocol_schema_cache_and_optional_fields(self):
        self.context.evs = self.evs
        self.evs.concepts["C1"] = self.raw
        tools = {tool.name: tool for tool in self.session(lambda client: client.list_tools()).tools}
        for kind in ("subsets", "mappings"):
            with self.subTest(kind=kind):
                name = f"get_concept_{kind}"
                result = self.session(
                    lambda client, name=name: client.call_tool(
                        name, {"terminology": "ncit", "release": "26.06e", "code": "C1"}
                    )
                )
                self.assertFalse(result.is_error)
                Draft202012Validator(tools[name].output_schema).validate(result.structured_content)
                self.assertEqual(len(result.structured_content[kind]), 1)
                self.assertEqual(
                    (result.meta["ttlMs"], result.meta["cacheScope"]), (86_400_000, "public")
                )
