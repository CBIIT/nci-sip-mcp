"""caDSR tool behavior against offline contract-crafted HTTP responses."""

from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from fakes import code_map, form
from fakes import data_element as element
from nci_sip_mcp import cursor
from nci_sip_mcp.caching import cache_call
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.registry import invoke
from test_cadsr_client import reply
from test_http_client import Reply, ServerTestCase


class CaDSRFixture(ServerTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def context(self, server):
        return Context(
            Settings(
                data_dir=Path(self.directory.name),
                cadsr_base_url=server.url,
                cadsr_ftp_url=server.url,
            )
        )

    def call(self, server, operation="get_data_element", **arguments):
        with cache_call() as hint:
            result = invoke(
                self.context(server), operation, _correlation_id="fixture-call", **arguments
            )
        self.hint = hint
        return result


class CaDSRContentTest(CaDSRFixture):
    def test_unpinned_element_preserves_own_fields_without_export_metadata(self):
        raw = element(AlternateNames=[{"name": "Alias"}])
        server = self.serve(reply({"DataElement": raw}))
        result = self.call(server, publicId="123")
        self.assertEqual({k: v for k, v in result.items() if k != "provenance"}, element())
        self.assertEqual(result["provenance"]["release"], {"registry": "cadsr"})
        self.assertEqual(result["provenance"]["correlationId"], "fixture-call")
        self.assertEqual(self.hint, {"ttlMs": 3_600_000, "cacheScope": "public"})
        self.assertEqual([path for path, _ in server.seen], ["/NCIAPI/1.0/api/DataElement/123"])

    def test_the_latest_version_is_never_answered_with_a_superseded_one(self):
        for operation, raw in (
            ("get_data_element", {"DataElement": element(latestVersionIndicator="No")}),
            ("get_form", {"form": form(latestVersionIndicator="No")}),
        ):
            with self.subTest(operation=operation):
                named = self.call(self.serve(reply(raw)), operation, publicId="123", version="2")
                self.assertEqual(named["version"], "2")
                latest = self.call(self.serve(reply(raw)), operation, publicId="123")
                self.assertIn("error", latest, latest)
                self.assertEqual(latest["error"]["code"], "upstream_unavailable")

    def test_question_text_resolves_the_full_item_and_preserves_requested_version(self):
        server = self.serve(
            reply(
                {
                    "DataElements": [
                        {"publicId": "456", "version": "1"},
                        {"publicId": "123", "version": "2"},
                    ]
                }
            ),
            reply({"DataElement": element()}),
        )
        result = self.call(server, questionText="A & B", version="2.0")
        self.assertNotIn("error", result)
        self.assertEqual((result["publicId"], result["version"]), ("123", "2"))
        self.assertEqual(result["dateModified"], "2026-08-25")
        self.assertEqual(parse_qs(urlsplit(server.seen[0][0]).query)["documentText"], ["A & B"])
        self.assertEqual(server.seen[1][0], "/NCIAPI/1.0/api/DataElement/123?version=2.0")

    def test_explicit_version_must_match_the_question(self):
        server = self.serve(
            reply({"DataElements": [{"publicId": "123", "version": "2"}]}),
            reply({"DataElement": element(version="1", longName="Other question's element")}),
        )
        result = self.call(server, questionText="A & B", version="1")
        self.assertIn("error", result, result)
        self.assertEqual(result["error"]["code"], "not_found")
        self.assertEqual(len(server.seen), 1)

    def test_ambiguous_question_names_candidates_without_fetching_one(self):
        server = self.serve(
            reply(
                {
                    "DataElements": [
                        {"publicId": "123", "version": "2"},
                        {"publicId": "456", "version": "1"},
                    ]
                }
            ),
        )
        result = self.call(server, questionText="Shared question")
        error = result["error"]
        self.assertEqual(error["code"], "invalid_request")
        self.assertEqual(error["details"]["parameter"], "questionText")
        self.assertIn("use a publicId from: 123, 456", error["message"])
        self.assertEqual(len(server.seen), 1)

    def test_versioned_ambiguity_names_only_qualifying_ids_without_a_detail_read(self):
        rows = [
            {"publicId": "123", "version": "2"},
            {"publicId": "456", "version": "1"},
            {"publicId": "789", "version": "2.00"},
        ]
        server = self.serve(reply({"DataElements": rows}))
        result = self.call(server, questionText="Shared question", version="2.0")
        self.assertEqual(len(server.seen), 1)
        error = result["error"]
        self.assertEqual(error["code"], "invalid_request")
        self.assertEqual(error["details"]["parameter"], "questionText")
        self.assertIn("use a publicId from: 123, 789", error["message"])
        self.assertNotIn("456", error["message"])

    def test_each_selected_section_has_the_spec_shape_and_nested_provenance(self):
        raw = element(
            ValueDomain={
                "type": "Enumerated",
                "PermissibleValues": [
                    {
                        "publicId": "800",
                        "value": "A",
                        "ValueMeaning": {
                            "publicId": "801",
                            "version": "1",
                            "longName": "Fixture meaning",
                            "Concepts": [
                                {
                                    "conceptCode": "C1",
                                    "longName": "Alpha",
                                    "primaryIndicator": "Yes",
                                }
                            ],
                        },
                    }
                ],
            },
            ClassificationSchemes=[
                {
                    "publicId": "700",
                    "version": "1",
                    "longName": "Fixture scheme",
                    "context": "TEST",
                    "ClassificationSchemeItems": [
                        {"publicId": "701", "version": "1", "longName": "Item"}
                    ],
                }
            ],
            DataElementConcept={
                "ObjectClass": {
                    "Concepts": [
                        {"conceptCode": "C2", "longName": "Object", "primaryIndicator": "Yes"}
                    ]
                },
                "Property": {
                    "Concepts": [
                        {"conceptCode": "C3", "longName": "Property", "primaryIndicator": "No"}
                    ]
                },
            },
            AlternateNames=[{"name": "Verbatim alias", "type": "Fixture"}],
        )
        expected = {
            "valueDomain": {"type": "Enumerated"},
            "alternateNames": raw["AlternateNames"],
            "conceptAssociations": [
                {"conceptCode": "C2", "longName": "Object", "role": "objectClass", "primary": True},
                {"conceptCode": "C3", "longName": "Property", "role": "property", "primary": False},
            ],
            "permissibleValues": [
                {
                    "publicId": "800",
                    "value": "A",
                    "valueMeaning": {
                        "publicId": "801",
                        "version": "1",
                        "longName": "Fixture meaning",
                        "concepts": [{"conceptCode": "C1", "longName": "Alpha", "primary": True}],
                    },
                }
            ],
            "classificationSchemes": [
                {
                    "publicId": "700",
                    "version": "1",
                    "longName": "Fixture scheme",
                    "context": "TEST",
                    "items": [{"publicId": "701", "version": "1", "longName": "Item"}],
                }
            ],
        }
        for section, value in expected.items():
            with self.subTest(section=section):
                server = self.serve(reply({"DataElement": raw}))
                result = self.call(server, publicId="123", include=[section, section])
                self.assertEqual(set(result) & set(expected), {section})
                actual = result[section]
                if section in ("permissibleValues", "classificationSchemes"):
                    self.assertEqual(actual[0].pop("provenance")["release"], {"registry": "cadsr"})
                self.assertEqual(actual, value)

    def test_each_section_item_carries_only_its_own_origin_and_licence(self):
        def scheme(identifier, **extra):
            row = {"publicId": identifier, "version": "1", "longName": "S", "context": "TEST"}
            return row | {"ClassificationSchemeItems": []} | extra

        raw = element(
            ClassificationSchemes=[
                scheme("700", dateModified="2026-01-01", licenseText="Scheme licence"),
                scheme("710"),
            ]
        )
        server = self.serve(reply({"DataElement": raw}))
        result = self.call(server, publicId="123", include=["classificationSchemes"])
        first, second = (row["provenance"] for row in result["classificationSchemes"])

        self.assertEqual(
            first["upstream"], {"publicId": "700", "version": "1", "dateModified": "2026-01-01"}
        )
        self.assertEqual(first["attribution"], "Scheme licence")
        self.assertEqual(second["upstream"], {"publicId": "710", "version": "1"})
        self.assertNotIn("attribution", second)
        self.assertNotIn("attribution", result["provenance"])
        self.assertEqual(result["provenance"]["upstream"]["publicId"], "123")

    def test_known_unavailable_capabilities_make_no_content_request(self):
        for tool, args in (
            ("get_data_element", {"longName": "Name"}),
            ("list_classification_schemes", {"context": "TEST"}),
        ):
            with self.subTest(tool=tool, args=args):
                server = self.serve()
                result = self.call(server, tool, **args)
                self.assertEqual(result["error"]["code"], "capability_unavailable")
                if tool == "get_data_element":
                    self.assertEqual(
                        result["error"]["details"]["capability"], "longName lookup (OP-C02)"
                    )
                self.assertEqual(server.seen, [])

    def test_informational_absence_and_no_question_candidates_are_not_found(self):
        for body, args in (
            ({"DataElement": None, "apiResponse": {"type": "I"}}, {"publicId": "123"}),
            ({"DataElements": []}, {"questionText": "Nothing"}),
        ):
            with self.subTest(args=args):
                result = self.call(self.serve(reply(body)), **args)
                self.assertEqual(result["error"]["code"], "not_found")
                self.assertEqual(result["error"]["details"], {"identifiers": list(args.values())})

    def test_wrong_item_identity_or_version_is_never_returned(self):
        for raw in (
            element("456"),
            element(version="3"),
            element(version=None),
            element(version="4e0"),
            element(workflowStatus=[]),
        ):
            with self.subTest(raw=raw):
                result = self.call(
                    self.serve(reply({"DataElement": raw})), publicId="123", version="2"
                )
                self.assertEqual(result["error"]["code"], "upstream_unavailable")

    def test_malformed_question_candidates_are_upstream_failures(self):
        for row in (
            {},
            {"publicId": "0"},
            {"publicId": 123},
            {"publicId": "456"},
            {"publicId": "456", "version": None},
            {"publicId": "456", "version": 2},
            {"publicId": "456", "version": "bad"},
            {"publicId": "456", "version": "2e0"},
        ):
            for selection in ({}, {"version": "2"}):
                with self.subTest(row=row, selection=selection):
                    # A usable match must not conceal a bad row or trigger a detail read.
                    rows = [{"publicId": "123", "version": "2"}, row] if selection else [row]
                    server = self.serve(
                        reply({"DataElements": rows}),
                        reply({"DataElement": element()}),
                    )
                    result = self.call(server, questionText="Q", **selection)
                    self.assertEqual(len(server.seen), 1)
                    self.assertEqual(result["error"]["code"], "upstream_unavailable")

    def test_a_null_section_is_empty_like_a_missing_one(self):
        for extra in ({}, {"AlternateNames": None}):
            with self.subTest(extra=extra):
                result = self.call(
                    self.serve(reply({"DataElement": element(**extra)})),
                    publicId="123",
                    include=["alternateNames"],
                )
                self.assertEqual(result["alternateNames"], [])

    def test_malformed_requested_sections_are_errors_not_empty_results(self):
        for extra, section in (
            ({"AlternateNames": {}}, "alternateNames"),
            ({"AlternateNames": ""}, "alternateNames"),
            ({"ValueDomain": None}, "valueDomain"),
            ({"ValueDomain": []}, "valueDomain"),
            ({"ClassificationSchemes": [1]}, "classificationSchemes"),
            (
                {"ValueDomain": {"PermissibleValues": [{"ValueMeaning": {"Concepts": [{}]}}]}},
                "permissibleValues",
            ),
        ):
            with self.subTest(extra=extra, section=section):
                result = self.call(
                    self.serve(reply({"DataElement": element(**extra)})),
                    publicId="123",
                    include=[section],
                )
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertEqual(result["error"]["details"]["surface"], "cadsr")

    def test_context_paging_keeps_names_and_never_adds_definitions(self):
        server = self.serve(
            reply({"contextNames": ["B", "A"]}), reply({"contextNames": ["B", "A"]})
        )
        first = self.call(server, "list_contexts", limit=1)
        second = self.call(server, "list_contexts", limit=1, cursor=first["nextCursor"])
        self.assertEqual([first["contexts"][0]["name"], second["contexts"][0]["name"]], ["B", "A"])
        self.assertEqual(set(second["contexts"][0]), {"name", "provenance"})
        self.assertNotIn("nextCursor", second)

    def test_cursor_past_the_end_of_a_shrunk_list_is_invalid_not_an_empty_last_page(self):
        server = self.serve(reply({"contextNames": ["B", "A"]}), reply({"contextNames": ["B"]}))
        first = self.call(server, "list_contexts", limit=1)
        second = self.call(server, "list_contexts", limit=1, cursor=first["nextCursor"])
        self.assertEqual(second["error"]["code"], "invalid_request")
        self.assertEqual(second["error"]["details"]["parameter"], "cursor")
        self.assertIn("beyond this list", second["error"]["message"])
        self.assertNotIn("contexts", second)

    def test_empty_context_list_is_short_lived_and_has_provenance(self):
        result = self.call(self.serve(reply({"contextNames": []})), "list_contexts")
        self.assertEqual(result["contexts"], [])
        self.assertEqual(result["provenance"]["release"], {"registry": "cadsr"})
        self.assertEqual(self.hint["ttlMs"], 3_600_000)

    def test_upstream_attribution_passes_through_without_local_licence_data(self):
        raw = element(licenseText="Fixture attribution supplied by the platform")
        result = self.call(self.serve(reply({"DataElement": raw})), publicId="123")
        self.assertEqual(result["provenance"]["attribution"], raw["licenseText"])

    def test_refused_cadsr_access_names_credentials_without_an_evs_remedy(self):
        result = self.call(self.serve(Reply(401)), "list_contexts")
        self.assertEqual(result["error"]["code"], "upstream_unavailable")
        self.assertIn("credentials", result["error"]["message"])
        self.assertNotIn("EVS", result["error"]["message"])

    def test_value_meaning_primary_is_upstream_fact_and_malformed_values_fail(self):
        for value, code, primary, valid in (
            ("A", "C1", "No", True),
            (None, "C1", "Yes", False),
            ("A", None, "Yes", False),
            ("A", "C1", None, False),
        ):
            with self.subTest(value=value, code=code, primary=primary):
                meaning = {
                    "publicId": "801",
                    "version": "1",
                    "longName": "Meaning",
                    "Concepts": [
                        {"conceptCode": code, "longName": "Concept", "primaryIndicator": primary}
                    ],
                }
                raw = element(
                    ValueDomain={
                        "PermissibleValues": [
                            {"publicId": "800", "value": value, "ValueMeaning": meaning},
                        ]
                    }
                )
                result = self.call(
                    self.serve(reply({"DataElement": raw})),
                    publicId="123",
                    include=["permissibleValues"],
                )
                if valid:
                    self.assertIs(
                        result["permissibleValues"][0]["valueMeaning"]["concepts"][0]["primary"],
                        False,
                    )
                else:
                    self.assertEqual(result["error"]["code"], "upstream_unavailable")


class CaDSRContentBoundaryTest(CaDSRFixture):
    def test_versioned_resource_retrieves_named_version_and_records_its_uri(self):
        server = self.serve(reply({"DataElement": element(version="1.5")}))
        result = self.call(server, "data_element_version_resource", publicId="123", version="1.50")
        self.assertEqual(result["version"], "1.5")
        self.assertEqual(server.seen[0][0], "/NCIAPI/1.0/api/DataElement/123?version=1.50")
        self.assertEqual(result["provenance"]["sourceUri"], server.url + server.seen[0][0])

    def test_invalid_arguments_precede_requests_for_every_content_tool(self):
        cases = (
            ("get_data_element", {}, "publicId"),
            ("get_data_element", {"publicId": "123", "questionText": "Q"}, "publicId"),
            ("get_data_element", {"publicId": ""}, "publicId"),
            ("get_data_element", {"publicId": "1/2"}, "publicId"),
            ("get_data_element", {"questionText": " "}, "questionText"),
            ("get_data_element", {"publicId": "0"}, "publicId"),
            ("get_data_element", {"publicId": 123}, "publicId"),
            ("get_data_element", {"questionText": 123}, "questionText"),
            ("get_data_element", {"publicId": "123", "version": "1.x"}, "version"),
            ("get_data_element", {"publicId": "123", "include": ["bad"]}, "include"),
            ("list_contexts", {"limit": 0}, "limit"),
            ("list_contexts", {"cursor": "bad"}, "cursor"),
            ("list_classification_schemes", {"limit": 0}, "limit"),
            ("list_classification_schemes", {"cursor": "bad"}, "cursor"),
            ("get_form", {"publicId": "123", "version": "1.x"}, "version"),
            ("get_form", {"publicId": "123", "keyword": "Q"}, "keyword"),
            ("get_permissible_value", {"permissibleValueId": "0"}, "permissibleValueId"),
            ("get_code_map", {"dataElementId": "0"}, "dataElementId"),
            ("get_code_map", {"limit": 0}, "limit"),
            ("get_code_map", {"cursor": "bad"}, "cursor"),
        )
        for tool, args, parameter in cases:
            with self.subTest(tool=tool, args=args):
                server = self.serve()
                result = self.call(server, tool, **args)
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], parameter)
                self.assertEqual(server.seen, [])

    def test_classification_context_is_validated_before_reporting_the_capability_gap(self):
        for value in ("", " ", 2, []):
            with self.subTest(value=value):
                server = self.serve()
                result = self.call(server, "list_classification_schemes", context=value)
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], "context")
                self.assertEqual(server.seen, [])

    def test_question_versions_are_one_candidate_and_text_is_verbatim(self):
        server = self.serve(
            reply(
                {
                    "DataElements": [
                        {"publicId": "123", "version": "2"},
                        {"publicId": "123", "version": "10"},
                        {"publicId": "123", "version": "3"},
                    ]
                }
            ),
            reply({"DataElement": element(version="10")}),
        )
        result = self.call(server, questionText="  A & B  ")
        self.assertNotIn("error", result)
        self.assertEqual(result["publicId"], "123")
        self.assertEqual(result["version"], "10")
        self.assertEqual(parse_qs(urlsplit(server.seen[0][0]).query)["documentText"], ["  A & B  "])
        self.assertEqual(server.seen[1][0], "/NCIAPI/1.0/api/DataElement/123?version=10")

    def test_multiple_requested_sections_are_all_returned(self):
        raw = element(AlternateNames=[{"name": "Alias"}], ValueDomain={"type": "Text"})
        result = self.call(
            self.serve(reply({"DataElement": raw})),
            publicId="123",
            include=["alternateNames", "valueDomain"],
        )
        self.assertTrue({"alternateNames", "valueDomain"}.issubset(result))
        self.assertEqual(result["alternateNames"], [{"name": "Alias"}])
        self.assertEqual(result["valueDomain"], {"type": "Text"})

    def test_invalid_nested_concepts_fail_with_cadsr_surface(self):
        for code, primary in (("C1", "Maybe"), (" ", "Yes")):
            with self.subTest(code=code, primary=primary):
                meaning = {
                    "publicId": "801",
                    "version": "1",
                    "longName": "Meaning",
                    "Concepts": [
                        {"conceptCode": code, "longName": "Concept", "primaryIndicator": primary}
                    ],
                }
                raw = element(
                    ValueDomain={
                        "PermissibleValues": [
                            {"publicId": "800", "value": "A", "ValueMeaning": meaning}
                        ]
                    }
                )
                result = self.call(
                    self.serve(reply({"DataElement": raw})),
                    publicId="123",
                    include=["permissibleValues"],
                )
                self.assertIn("error", result)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertEqual(result["error"]["details"]["surface"], "cadsr")

    def test_content_provenance_records_source_uri_and_modified_date(self):
        cases = (
            (
                "get_data_element",
                {"publicId": "123", "version": "2"},
                {"DataElement": element()},
                None,
            ),
            ("list_contexts", {}, {"contextNames": ["TEST"]}, "contexts"),
            ("get_code_map", {}, {"CRDCDataElements": [code_map()]}, "codeMaps"),
        )
        for tool, args, payload, key in cases:
            with self.subTest(tool=tool):
                server = self.serve(reply(payload))
                result = self.call(server, tool, **args)
                item = result if key is None else result[key][0]
                provenance = item["provenance"]
                self.assertEqual(provenance["source"], "cadsr_rest")
                self.assertEqual(provenance["sourceUri"], server.url + server.seen[-1][0])
                self.assertEqual(provenance["release"], {"registry": "cadsr"})
                if key is None:
                    self.assertEqual(
                        provenance["upstream"],
                        {
                            "publicId": "123",
                            "version": "2",
                            "dateModified": element()["dateModified"],
                        },
                    )
                if key is not None:
                    self.assertNotIn("provenance", result)

    def test_context_page_limit_is_one_thousand_and_cursor_binds_limit(self):
        server = self.serve(reply({"contextNames": [str(i) for i in range(1001)]}))
        result = self.call(server, "list_contexts", limit=1001)
        self.assertEqual(len(result["contexts"]), 1000)
        changed = self.call(server, "list_contexts", limit=999, cursor=result["nextCursor"])
        self.assertEqual(changed["error"]["code"], "invalid_request")
        self.assertEqual(len(server.seen), 1)

    def test_classification_cursor_binds_context_and_clamped_limit(self):
        args = {
            "tool": "list_classification_schemes",
            "context": "TEST",
            "limit": 1000,
            "registryRelease": None,
        }
        token = cursor.encode(args, 1000)
        server = self.serve()
        result = self.call(
            server, "list_classification_schemes", context="TEST", limit=1001, cursor=token
        )
        self.assertEqual(result["error"]["code"], "capability_unavailable")
        result = self.call(
            server, "list_classification_schemes", context="OTHER", limit=1000, cursor=token
        )
        self.assertEqual(result["error"]["code"], "invalid_request")
        self.assertEqual(server.seen, [])
