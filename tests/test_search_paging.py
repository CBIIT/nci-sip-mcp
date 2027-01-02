import base64
import json
import logging
from dataclasses import replace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from index_cases import activate_sample, inactive_build, open_test_index

from fakes import concept, release, terminology_row
from nci_sip_mcp.bounds import Budget, budgeted
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.evs import EVSClient, EVSReleaseNotFoundError
from nci_sip_mcp.indexing import SemanticIndex
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evs_client import FakeResponse
from test_release_cursor_validation import padded_token
from test_server import ServerFixture, pinned


class IndexedSearchTest(ServerFixture):
    def setUp(self):
        super().setUp()
        activate_sample(
            self.local_index, [concept(f"C{i}", "Kinase", active=True) for i in range(1, 6)]
        )

    def search(self, **arguments):
        return invoke(
            self.context,
            "search_concepts",
            **(
                {
                    "terminology": "ncit",
                    "release": "26.06e",
                    "query": "Kinase",
                    "mode": "semantic",
                    "limit": 2,
                }
                | arguments
            ),
        )

    def test_both_indexed_modes_page_all_matches_with_stable_ties(self):
        for mode in ("semantic", "hybrid"):
            with self.subTest(mode=mode):
                first = self.search(mode=mode)
                second = self.search(mode=mode, cursor=first["nextCursor"])
                last = self.search(mode=mode, cursor=second["nextCursor"])
                codes = [
                    hit["concept"]["code"]
                    for page in (first, second, last)
                    for hit in page["results"]
                ]
                self.assertEqual(codes, [f"C{i}" for i in range(1, 6)])
                self.assertEqual([page["totalKnown"] for page in (first, second, last)], [5, 5, 5])
                self.assertNotIn("nextCursor", last)
                self.assertNotIn("truncation", first)

    def test_a_same_release_replacement_expires_the_cursor(self):
        first = self.search()
        activate_sample(self.local_index, [concept("C6", "Kinase", active=True)])
        result = self.search(cursor=first["nextCursor"])
        self.assertEqual(result["error"]["code"], "cursor_expired")
        self.assertEqual(
            result["error"]["details"],
            {
                "cursorRelease": "26.06e",
                "currentRelease": "26.06e",
            },
        )
        self.assertEqual(
            result["error"]["message"],
            "The active index build changed. Restart the search against the active build.",
        )

    def test_cursor_expires_when_a_different_model_activates_during_continuation(self):
        first = self.search()
        other_index = open_test_index(self.settings.data_dir, HashingEmbeddingProvider(32))
        replacement = inactive_build(other_index, [concept("C9", "Kinase", active=True)])
        find_page = SemanticIndex.search_page

        def after_first_check(index, *args, **kwargs):
            other_index.activate(replacement.build_id)
            return find_page(index, *args, **kwargs)

        with patch.object(SemanticIndex, "search_page", after_first_check):
            continued = self.search(cursor=first["nextCursor"])

        self.assertNotIn("results", continued)
        self.assertEqual(continued["error"]["code"], "cursor_expired", continued)
        self.assertEqual(
            continued["error"]["message"],
            "The active index build changed. Restart the search against the active build.",
        )

    def test_cursor_expires_when_its_build_is_removed_during_continuation(self):
        first = self.search()
        operator = open_test_index(self.settings.data_dir)
        provider = self.context.embedding_provider
        embed = provider.embed

        def activate_twice_then_embed(texts):
            # The second activation deletes the build that the cursor and this page read.
            for code in ("C8", "C9"):
                build = inactive_build(operator, [concept(code, "Kinase", active=True)])
                operator.activate(build.build_id)
            return embed(texts)

        with patch.object(provider, "embed", side_effect=activate_twice_then_embed):
            continued = self.search(cursor=first["nextCursor"])

        self.assertEqual(continued["error"]["code"], "cursor_expired", continued)

    def test_retirement_filters_before_count_and_page_selection(self):
        self.evs.rows = [
            terminology_row()
            | {
                "metadata": {
                    "retiredStatusValue": "retired-test",
                    "conceptStatuses": ["retired-test"],
                }
            }
        ]
        activate_sample(
            self.local_index,
            [
                concept(f"C{i}", "Kinase", active=False, conceptStatus="retired-test")
                for i in (2, 4, 6)
            ],
        )
        first = self.search(retired="only")
        last = self.search(retired="only", cursor=first["nextCursor"])
        self.assertEqual([hit["concept"]["code"] for hit in first["results"]], ["C2", "C4"])
        self.assertEqual([hit["concept"]["code"] for hit in last["results"]], ["C6"])
        self.assertEqual(first["totalKnown"], 3)
        self.assertNotIn("nextCursor", last)

    def test_missing_numpy_is_a_capability_error_not_a_partial_ranking(self):
        with patch.dict("sys.modules", {"numpy": None}):
            result = self.search()
        self.assertEqual(result["error"]["code"], "capability_unavailable")
        self.assertEqual(
            result["error"]["message"],
            "Exact indexed search needs NumPy. Install the 'index' extra and retry.",
        )
        self.assertEqual(
            result["error"]["details"], {"capability": "semantic/hybrid index scoring"}
        )
        self.assertNotIn("results", result)

    def test_an_indexed_cursor_requires_its_internal_build_identity(self):
        first = self.search()
        payload = json.loads(base64.urlsafe_b64decode(first["nextCursor"]))
        for build in (None, "bad", 12):
            with self.subTest(build=build):
                token = base64.urlsafe_b64encode(
                    json.dumps(payload | {"build": build}).encode()
                ).decode()
                self.assertEqual(self.search(cursor=token)["error"]["code"], "invalid_request")

    def test_page_count_and_identity_share_a_snapshot_during_activation(self):
        replacement = inactive_build(self.local_index, [concept("C9", "Kinase", active=True)])

        provider = self.context.embedding_provider
        embed = provider.embed

        def activate_then_embed(texts):
            # Query embedding runs after the selected snapshot was read, before ranking it.
            self.local_index.activate(replacement.build_id)
            return embed(texts)

        with patch.object(provider, "embed", side_effect=activate_then_embed):
            first = self.search()
        self.assertEqual(first["totalKnown"], 5)
        self.assertEqual([hit["concept"]["code"] for hit in first["results"]], ["C1", "C2"])
        continued = self.search(cursor=first["nextCursor"])
        self.assertEqual(continued["error"]["code"], "cursor_expired")


class SearchFixture(ServerFixture):
    def setUp(self):
        super().setUp()
        self.context.evs = EVSClient(
            "https://evs.invalid", max_attempts=1, user_agent=product_user_agent()
        )

    def search(self, **arguments):
        return invoke(
            self.context,
            "search_concepts",
            **({"terminology": "ncit", "release": "26.06e", "query": "kinase"} | arguments),
        )

    def replies(self, bodies):
        return patch(
            "nci_sip_mcp.http_client._open",
            side_effect=[FakeResponse(json.dumps(body).encode()) for body in bodies],
        )


class LiveSearchTest(SearchFixture):
    def test_duplicate_search_identities_fail_instead_of_concealing_missing_matches(self):
        row = concept("C1", active=True)
        for mode in ("lexical", "typeahead"):
            with self.subTest(mode=mode), self.replies([{"total": 2, "concepts": [row, row]}]):
                result = self.search(mode=mode)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn("results", result)

    def test_lexical_pages_preserve_order_highlights_and_stop_at_the_last_page(self):
        first = concept(
            "C2",
            active=True,
            highlight="<em>kinase</em> & text",
            synonyms=[{"name": "Protein kinase", "source": "NCI"}],
        )
        second = concept("C1", active=False, conceptStatus="Retired_Concept")
        with self.replies(
            [
                {"total": 2, "concepts": [first], "parameters": {"fromRecord": 0}},
                {"total": 2, "concepts": [second], "parameters": {"fromRecord": 1}},
            ]
        ) as opened:
            page = self.search(limit=1)
            last = self.search(limit=1, cursor=page["nextCursor"])
        self.assertEqual([p["results"][0]["concept"]["code"] for p in (page, last)], ["C2", "C1"])
        self.assertNotIn("provenance", page)
        self.assertNotIn("provenance", last)
        self.assertEqual(page["results"][0]["matchedOn"], first["highlight"])
        self.assertTrue(
            {"synonyms", "definitions", "properties", "semanticType"}.isdisjoint(
                page["results"][0]["concept"]
            )
        )
        self.assertNotIn("score", page["results"][0])
        self.assertNotIn("matchedOn", last["results"][0])
        self.assertNotIn("nextCursor", last)
        self.assertNotIn("truncation", page)
        self.assertEqual(page["totalKnown"], 2)
        provenance = page["results"][0]["concept"]["provenance"]
        self.assertEqual(provenance["upstream"], {"terminology": "ncit", "version": "26.06e"})
        self.assertEqual(provenance["sourceUri"], opened.call_args_list[0].args[0].full_url)
        self.assertIn("fromRecord=1", opened.call_args_list[1].args[0].full_url)

    def test_typeahead_omits_score_and_highlight_and_encodes_the_whole_query(self):
        query = "a & b/+?é"
        row = concept("C1", active=True, highlight="unexpected")
        with self.replies([{"total": 1, "concepts": [row]}]) as opened:
            result = self.search(query=query, mode="typeahead")
        self.assertEqual(set(result["results"][0]), {"concept"})
        provenance = result["results"][0]["concept"]["provenance"]
        self.assertEqual(provenance["upstream"], {"terminology": "ncit", "version": "26.06e"})
        self.assertEqual(provenance["sourceUri"], opened.call_args.args[0].full_url)
        params = parse_qs(urlsplit(opened.call_args.args[0].full_url).query)
        self.assertEqual(params["term"], [query])
        self.assertEqual(params["type"], ["startsWith"])

    def test_empty_matches_have_live_provenance(self):
        with self.replies([{"total": 0}]):
            result = self.search(query="One", limit=1)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["totalKnown"], 0)
        self.assertNotIn("nextCursor", result)
        provenance = result["provenance"]
        self.assertEqual(provenance["release"]["identifier"], "26.06e")
        self.assertEqual(provenance["servedBy"], "live")
        self.assertNotIn("upstream", provenance)
        self.assertEqual(
            provenance["sourceUri"],
            "https://evs.invalid/api/v1/concept/ncit_26.06e/search?term=One&type=contains"
            "&include=minimal%2Chighlights&fromRecord=0&pageSize=1",
        )

    def test_explicit_defaults_continue_a_cursor_issued_with_defaults_omitted(self):
        rows = [concept(f"C{i}", active=True) for i in range(1, 12)]
        with self.replies(
            [{"total": 11, "concepts": rows[:10]}, {"total": 11, "concepts": rows[10:]}]
        ):
            first = self.search()
            last = self.search(
                mode="lexical", retired="include", limit=10, cursor=first["nextCursor"]
            )
        self.assertEqual(last["results"][0]["concept"]["code"], "C11")
        self.assertNotIn("nextCursor", last)

    def test_changed_arguments_are_invalid_before_an_upstream_request(self):
        with self.replies([{"total": 2, "concepts": [concept("C1", active=True)]}]):
            first = self.search(limit=1)
        next_page = {"total": 2, "concepts": [concept("C2", active=True)]}
        for change in (
            {"query": "other"},
            {"mode": "typeahead"},
            {"retired": "only"},
            {"limit": 2},
            {"release": "other"},
            {"terminology": "other"},
        ):
            with self.subTest(change=change), self.replies([next_page]) as opened:
                result = self.search(**({"limit": 1, "cursor": first["nextCursor"]} | change))
                self.assertEqual(opened.call_count, 0)
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], "cursor")

    def test_deeply_nested_and_invalid_cursors_are_invalid_before_network(self):
        nested = base64.urlsafe_b64encode(("[" * 1500 + "0" + "]" * 1500).encode()).decode()
        for cursor in (nested, "", "bad", "e30=", "x" * 9000):
            with self.subTest(cursor=cursor[:12]), self.replies([]):
                self.assertEqual(self.search(cursor=cursor)["error"]["code"], "invalid_request")

    def test_retired_only_uses_pinned_status_and_warns_on_a_wrong_record_status(self):
        """Live retired filtering preserves both matching and mismatching record statuses.

        Dropping a whole page because one EVS row has a different status loses valid results;
        rewriting that row would misstate upstream data. Existing coverage checks the correct
        status and response echo, but not a record-local warning; this live search tool boundary
        owns the returned record, total, and warning.
        """
        metadata = release().to_dict() | {
            "metadata": {"retiredStatusValue": "retired-test", "conceptStatuses": ["retired-test"]}
        }
        listing = [metadata | {"version": "26.01a"}, metadata | {"terminology": "other"}, metadata]
        row = concept("C1", active=False, conceptStatus="retired-test")
        page = {"total": 1, "parameters": {"conceptStatus": ["retired-test"]}}
        with self.replies([listing, page | {"concepts": [row]}]) as opened:
            result = self.search(retired="only")
        self.assertIn("results", result, result)
        self.assertEqual(result["results"][0]["concept"]["status"], "retired-test")
        self.assertIn("conceptStatus=retired-test", opened.call_args_list[1].args[0].full_url)

        wrong_status = row | {"conceptStatus": "Obsolete"}
        with self.replies([listing, page | {"concepts": [wrong_status]}]):
            result = self.search(retired="only")
        self.assertNotIn("error", result, result)
        self.assertEqual(result["totalKnown"], 1)
        self.assertEqual(len(result["results"]), 1)
        record = result["results"][0]["concept"]
        self.assertEqual((record["active"], record["status"]), (False, "Obsolete"))
        self.assertEqual(
            record["warning"], "EVS retirement status conflicts with the retired-only filter."
        )

    def test_unselectable_retirement_is_invalid_without_a_search_request(self):
        metadata = release().to_dict() | {
            "metadata": {"retiredStatusValue": "true", "conceptStatuses": ["DEFAULT"]}
        }
        with self.replies([[metadata]]):
            result = self.search(retired="only")
        self.assertEqual(result["error"]["code"], "invalid_request")

    def test_unusable_pages_report_upstream_unavailable_without_results(self):
        row = concept("C1", active=True)
        pages = [
            {"total": True, "concepts": [row]},
            {"total": -1, "concepts": []},
            {"total": 1, "concepts": []},
            {"total": 0, "concepts": [row]},
            {"total": 1, "concepts": [None]},
            {"total": 1, "concepts": [row | {"highlight": None}]},
            {"total": 1, "concepts": [row | {"code": ""}]},
            {"total": 1, "concepts": [row], "parameters": {"fromRecord": 5}},
        ]
        for page in pages:
            with self.subTest(page=page), self.replies([page]):
                result = self.search()
                self.assertIn("error", result, result)
                self.assertEqual(result["error"]["code"], "upstream_unavailable")
                self.assertNotIn("results", result)

    def test_wrong_release_search_page_reports_the_conflict_without_results(self):
        cases = (("26.01a", {"served": ["26.01a"]}), ("-25.01d", {"withheld": ["served"]}))
        for version, detail in cases:
            row = concept("C1", active=True, version=version)
            with self.subTest(version=version), self.replies([{"total": 1, "concepts": [row]}]):
                result = self.search()
                self.assertEqual(result["error"]["code"], "release_mismatch")
                self.assertEqual(
                    result["error"]["details"], {"requested": "26.06e", "source": "evs"} | detail
                )
                self.assertNotIn("results", result)

    def test_an_empty_page_that_reports_another_release_proves_no_absence(self):
        for reported, code, served in (
            (["ncit_26.06e"], None, None),
            (["ncit_26.01a"], "release_mismatch", ["26.01a"]),
            (["other_26.06e"], "upstream_unavailable", None),
            ("ncit_26.06e", "upstream_unavailable", None),
        ):
            page = {"total": 0, "parameters": {"terminology": reported}}
            with self.subTest(reported=reported), self.replies([page]):
                result = self.search()
                if code is None:
                    self.assertEqual(result["results"], [])
                    self.assertEqual(result["provenance"]["release"]["identifier"], "26.06e")
                    continue
                self.assertNotIn("results", result)
                self.assertEqual(result["error"]["code"], code)
                self.assertEqual(result["error"].get("details", {}).get("served"), served)
                if served is not None:
                    self.assertEqual(result["error"]["details"]["requested"], "26.06e")

    def test_withdrawn_cursor_discovers_current_only_after_the_pinned_failure(self):
        with self.replies([{"total": 2, "concepts": [concept("C1", active=True)]}]):
            first = self.search(limit=1)
        with patch.object(
            self.context.evs, "search_concepts", side_effect=EVSReleaseNotFoundError("withdrawn")
        ):
            with self.replies([[terminology_row(version="new")]]):
                result = self.search(limit=1, cursor=first["nextCursor"])
            with self.replies([]):
                initial = self.search()
        self.assertEqual(result["error"]["code"], "cursor_expired")
        self.assertEqual(
            result["error"]["details"], {"cursorRelease": "26.06e", "currentRelease": "new"}
        )
        self.assertEqual(initial["error"]["code"], "release_not_available")

    def test_a_withdrawn_cursor_of_a_terminology_without_channels_names_its_latest_release(self):
        row = concept("GO:0000001", terminology="go", version="2026-06-01", active=True)
        pinned = {"terminology": "go", "release": "2026-06-01", "limit": 1}
        with self.replies([{"total": 2, "concepts": [row]}]):
            first = self.search(**pinned)
        listing = [{"terminology": "go", "version": "2026-07-26", "latest": True}]
        with (
            patch.object(
                self.context.evs, "search_concepts", side_effect=EVSReleaseNotFoundError("gone")
            ),
            self.replies([listing]) as opened,
        ):
            error = self.search(cursor=first["nextCursor"], **pinned)["error"]
        self.assertEqual(error["code"], "cursor_expired", error)
        self.assertEqual(
            error["details"], {"cursorRelease": "2026-06-01", "currentRelease": "2026-07-26"}
        )
        request = opened.call_args.args[0]
        self.assertEqual(
            parse_qs(urlsplit(request.full_url).query), {"terminology": ["go"], "latest": ["true"]}
        )

    def test_retired_only_rejects_malformed_or_ambiguous_metadata(self):
        row = terminology_row()
        listings = [
            [row, row],
            [row | {"metadata": "bad"}],
            [row | {"metadata": {"conceptStatuses": "retired-test"}}],
        ]
        for listing in listings:
            with self.subTest(listing=listing), self.replies([listing]):
                self.assertEqual(
                    self.search(retired="only")["error"]["code"], "upstream_unavailable"
                )

    def test_retired_only_warns_on_an_active_record_without_dropping_it(self):
        """A contradictory active EVS match remains visible with its stored status and warning.

        Rejecting the whole page for one active match discards the upstream row; changing its
        status falsifies the source. Existing coverage has no successful page-local warning case;
        this live search tool boundary checks the item and its reported total.
        """
        metadata = terminology_row() | {
            "metadata": {
                "retiredStatusValue": "retired-test",
                "conceptStatuses": ["retired-test"],
            }
        }
        row = concept("C1", active=True, conceptStatus="retired-test")
        page = {"total": 1, "concepts": [row], "parameters": {"conceptStatus": ["retired-test"]}}
        with self.replies([[metadata], page]):
            result = self.search(retired="only")
        self.assertNotIn("error", result, result)
        self.assertEqual(result["totalKnown"], 1)
        self.assertEqual(len(result["results"]), 1)
        record = result["results"][0]["concept"]
        self.assertEqual((record["active"], record["status"]), (True, "retired-test"))
        self.assertEqual(
            record["warning"], "EVS retirement status conflicts with the retired-only filter."
        )


class FilteredSearchTest(SearchFixture):
    def catalog(self, name="FDA_UNII_Code"):
        return [{"code": "P319", "name": name, "terminology": "ncit", "version": "26.06e"}]

    def property_echo(self, name="FDA_UNII_Code", value="R16CO5Y76E", **other):
        return {"property": [name], "value": value} | other

    def filtered(self, **arguments):
        params = {
            "terminology": "ncit",
            "release": "26.06e",
            "property": "FDA_UNII_Code",
            "propertyValue": "R16CO5Y76E",
            "limit": 1,
        } | arguments
        return self.session(lambda client: client.call_tool("search_concepts", params))

    def test_filtered_page_refuses_each_missing_unreadable_or_different_filter(self):
        status = "Retired_Concept"
        metadata = terminology_row() | {
            "metadata": {"retiredStatusValue": status, "conceptStatuses": [status]}
        }
        members = {"total": 1, "concepts": [concept("C1", active=False, conceptStatus=status)]}
        echoes = {
            "property": ["P319"],
            "value": " R16CO5Y76E ",
            "subset": ["C157225"],
            "conceptStatus": [status],
        }
        for field, unreadable, different in (
            ("property", "P319", ["FDA_UNII_Code"]),
            ("value", [" R16CO5Y76E "], "R16CO5Y76E"),
            ("subset", "C157225", ["C157225", "C1"]),
            ("conceptStatus", status, ["Obsolete_Concept"]),
        ):
            missing = {key: value for key, value in echoes.items() if key != field}
            for label, parameters in (
                ("missing", missing),
                ("unreadable", echoes | {field: unreadable}),
                ("different", echoes | {field: different}),
            ):
                with (
                    self.subTest(field=field, problem=label),
                    self.replies(
                        [[metadata], self.catalog(), members | {"parameters": parameters}]
                    ),
                ):
                    result = self.filtered(
                        property="P319",
                        propertyValue=" R16CO5Y76E ",
                        subset="C157225",
                        retired="only",
                    )
                self.assertTrue(result.is_error, result.structured_content)
                self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
                self.assertNotIn("results", result.structured_content)

    def test_empty_filtered_page_refuses_a_missing_or_unreadable_parameter_list(self):
        for echo in ({}, {"parameters": ["C157225"]}):
            with self.subTest(echo=echo), self.replies([{"total": 0} | echo]):
                result = self.filtered(
                    query="a", property=None, propertyValue=None, subset="C157225"
                )
            self.assertTrue(result.is_error, result.structured_content)
            self.assertEqual(result.structured_content["error"]["code"], "upstream_unavailable")
            self.assertNotIn("results", result.structured_content)

    def test_missing_property_partner_is_named_exactly_with_query_present(self):
        for change, missing in (
            ({"property": None}, "property"),
            ({"propertyValue": None}, "propertyValue"),
        ):
            with self.subTest(missing=missing), self.replies([{"total": 0}]) as opened:
                result = self.filtered(query="kinase", **change)
                self.assertTrue(result.is_error, result.structured_content)
                self.assertEqual(result.structured_content["error"]["code"], "invalid_request")
                self.assertEqual(
                    result.structured_content["error"]["details"]["parameter"], missing
                )
                self.assertEqual(opened.call_count, 0)

    def test_blank_query_with_complete_property_pair_is_invalid_before_catalog(self):
        for query in ("", " ", "\t\n"):
            with self.subTest(query=query), self.replies([self.catalog(), {"total": 0}]) as opened:
                result = self.filtered(query=query)
            self.assertTrue(result.is_error, result.structured_content)
            self.assertEqual(result.structured_content["error"]["code"], "invalid_request")
            self.assertEqual(result.structured_content["error"]["details"]["parameter"], "query")
            self.assertEqual(opened.call_count, 0)

    def test_property_continuation_rechecks_catalog_preserves_value_and_omits_term(self):
        value = " R16CO5Y76E "
        arguments = {"query": None, "property": "FDA_UNII_Code", "propertyValue": value, "limit": 1}
        page = {"total": 2, "parameters": self.property_echo(value=value)}
        replies = [
            self.catalog(),
            page | {"concepts": [concept("C1", active=True)]},
            self.catalog(),
            page | {"concepts": [concept("C2", active=True)]},
        ]
        budget = Budget(requests=4)
        with self.replies(replies) as opened, budgeted(budget):
            first = self.search(**arguments)
            self.assertNotIn("error", first, first)
            first_attempts = budget.attempts
            last = self.search(**arguments, cursor=first["nextCursor"])
        urls = [call.args[0].full_url for call in opened.call_args_list]
        catalog_url = "https://evs.invalid/api/v1/metadata/ncit_26.06e/properties?include=minimal"
        self.assertEqual([url for url in urls if "/metadata/" in url], [catalog_url, catalog_url])
        self.assertNotIn("error", last, last)
        self.assertEqual([first_attempts, budget.attempts - first_attempts], [2, 2])
        self.assertEqual(
            [first["results"][0]["concept"]["code"], last["results"][0]["concept"]["code"]],
            ["C1", "C2"],
        )
        for page, index, offset in ((first, 1, "0"), (last, 3, "1")):
            params = parse_qs(urlsplit(urls[index]).query, keep_blank_values=True)
            self.assertNotIn("term", params)
            self.assertEqual(params.get("property"), ["FDA_UNII_Code"])
            self.assertEqual(params.get("value"), [value])
            self.assertEqual(params.get("fromRecord"), [offset])
            source_params = parse_qs(
                urlsplit(page["results"][0]["concept"]["provenance"]["sourceUri"]).query,
                keep_blank_values=True,
            )
            self.assertNotIn("term", source_params)
            self.assertEqual(source_params.get("value"), [value])
            self.assertEqual(source_params, params)

    def test_queryless_property_lookup_reads_the_pinned_catalog_then_returns_the_match(self):
        """Given a UNII without a name, MCP returns the pinned match, not a missing-query error."""
        row = concept("C287", "Aspirin", active=True)
        for property_name in ("FDA_UNII_Code", "P319"):
            page = {"total": 1, "concepts": [row], "parameters": self.property_echo(property_name)}
            with (
                self.subTest(property=property_name),
                self.replies([self.catalog(), page]) as opened,
            ):
                result = self.filtered(property=property_name)
                self.assertFalse(result.is_error, result.structured_content)
                data = result.structured_content
                self.assertEqual(data["results"][0]["concept"]["code"], "C287")
                self.assertEqual(data["totalKnown"], 1)
                self.assertNotIn("matchedOn", data["results"][0])
                self.assertEqual(
                    data["results"][0]["concept"]["provenance"]["sourceUri"],
                    opened.call_args_list[1].args[0].full_url,
                )
                urls = [call.args[0].full_url for call in opened.call_args_list]
                self.assertEqual(
                    urls[0],
                    "https://evs.invalid/api/v1/metadata/ncit_26.06e/properties?include=minimal",
                )
                params = parse_qs(urlsplit(urls[1]).query)
                self.assertNotIn("term", params)
                self.assertEqual(params["property"], [property_name])
                self.assertEqual(params["value"], ["R16CO5Y76E"])

    def test_unknown_property_is_refused_after_one_catalog_read_with_case_sensitive_guidance(self):
        for name in ("UNII", "fda_unii_code", "p319"):
            with self.subTest(property=name), self.replies([self.catalog()]) as opened:
                result = self.filtered(property=name)
                self.assertTrue(result.is_error, result.structured_content)
                error = result.structured_content["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertEqual(error["details"]["parameter"], "property")
                self.assertIn("not listed for this release", error["message"])
                self.assertIn("case-sensitive", error["message"])
                self.assertIn("get_concept", error["message"])
                self.assertIn("properties", error["message"])
                self.assertEqual(opened.call_count, 1)

    def test_known_property_with_no_value_match_is_empty_success_with_the_actual_search_uri(self):
        page = {"total": 0, "parameters": self.property_echo(value="no-match")}
        with self.replies([self.catalog(), page]) as opened:
            result = self.filtered(propertyValue="no-match")
        self.assertFalse(result.is_error, result.structured_content)
        data = result.structured_content
        self.assertEqual((data["results"], data["totalKnown"]), ([], 0))
        self.assertNotIn("nextCursor", data)
        self.assertEqual(data["provenance"]["sourceUri"], opened.call_args_list[1].args[0].full_url)

    def test_property_catalog_is_not_cached_across_calls_and_spends_the_request_budget(self):
        page = {"total": 0, "parameters": self.property_echo()}
        with self.replies([self.catalog(), page, self.catalog(), page]) as opened:
            for _ in range(2):
                result = self.filtered()
                self.assertFalse(result.is_error, result.structured_content)
        self.assertEqual(
            len([c for c in opened.call_args_list if "/metadata/" in c.args[0].full_url]), 2
        )
        with budgeted(Budget(requests=1)), self.replies([self.catalog()]) as opened:
            data = self.search(query=None, property="FDA_UNII_Code", propertyValue="x")
        self.assertEqual(data["error"]["code"], "bound_exceeded")
        self.assertEqual(data["error"]["details"]["reached"], 1)
        self.assertEqual(opened.call_count, 1)

    def test_indexed_filters_are_refused_before_io_with_both_owner_approved_next_steps(self):
        words = "Resend with mode lexical or typeahead to filter by words."
        meaning = (
            "To search by meaning within a subset, run the search without filters and keep the "
            "results that get_concept_subsets or expand_value_set places in the subset."
        )
        for mode in ("semantic", "hybrid"):
            for selector in (
                {"subset": "C157225"},
                {"subset": "C157225", "property": None, "propertyValue": None},
                {"property": "FDA_UNII_Code", "propertyValue": "x"},
            ):
                with self.subTest(mode=mode, selector=selector), self.replies([]) as opened:
                    result = self.filtered(query="kinase", mode=mode, **selector)
                    self.assertTrue(result.is_error, result.structured_content)
                    error = result.structured_content["error"]
                    self.assertEqual(error["code"], "invalid_request")
                    self.assertIn(words, error["message"])
                    self.assertIn(meaning, error["message"])
                    self.assertEqual(opened.call_count, 0)

    def test_subset_alone_and_non_ncit_subset_calls_have_actionable_local_refusals(self):
        with self.replies([]) as opened:
            alone = self.filtered(property=None, propertyValue=None, subset="C157225")
            other = self.filtered(
                query="x", terminology="go", property=None, propertyValue=None, subset="*"
            )
        self.assertTrue(alone.is_error, alone.structured_content)
        self.assertIn("expand_value_set", alone.structured_content["error"]["message"])
        self.assertTrue(other.is_error, other.structured_content)
        self.assertIn("NCIt only", other.structured_content["error"]["message"])
        self.assertEqual(opened.call_count, 0)

    def test_subset_filters_and_cursor_arguments_keep_exact_values_and_page_provenance(self):
        for subset in ("C157225", "*"):
            page = {"total": 2, "parameters": {"subset": [subset]}}
            with (
                self.subTest(subset=subset),
                self.replies(
                    [
                        page | {"concepts": [concept("C1", active=True)]},
                        page | {"concepts": [concept("C2", active=True)]},
                    ]
                ) as opened,
            ):
                first = self.filtered(query="a", property=None, propertyValue=None, subset=subset)
                self.assertFalse(first.is_error, first.structured_content)
                cursor = first.structured_content["nextCursor"]
                last = self.filtered(
                    query="a", property=None, propertyValue=None, subset=subset, cursor=cursor
                )
                self.assertFalse(last.is_error, last.structured_content)
                self.assertEqual(
                    [first.structured_content["totalKnown"], last.structured_content["totalKnown"]],
                    [2, 2],
                )
                self.assertNotIn("nextCursor", last.structured_content)
                for reply, call in zip((first, last), opened.call_args_list, strict=True):
                    self.assertEqual(
                        reply.structured_content["results"][0]["concept"]["provenance"][
                            "sourceUri"
                        ],
                        call.args[0].full_url,
                    )
                    self.assertEqual(
                        parse_qs(urlsplit(call.args[0].full_url).query)["subset"], [subset]
                    )
            with self.replies([]) as opened:
                changed = self.filtered(
                    query="a", property=None, propertyValue=None, subset=None, cursor=cursor
                )
            self.assertTrue(changed.is_error, changed.structured_content)
            self.assertEqual(changed.structured_content["error"]["details"]["parameter"], "cursor")
            self.assertEqual(opened.call_count, 0)

    def test_catalog_failure_invalid_identity_or_wrong_release_refuses_search(self):
        invalid_bodies = (
            [],
            {"apiResponse": {"type": "E", "message": "unavailable"}},
            {},
            [{"code": "P319", "name": None}],
            [{"code": None, "name": "FDA_UNII_Code"}],
        )
        row = self.catalog()[0]
        cases = [(body, "FDA_UNII_Code", "upstream_unavailable") for body in invalid_bodies]
        for field, value, property_name in (
            ("code", "", "FDA_UNII_Code"),
            ("name", "", "P319"),
            ("code", 319, "FDA_UNII_Code"),
            ("name", ["FDA_UNII_Code"], "P319"),
        ):
            cases.append(([row | {field: value}], property_name, "upstream_unavailable"))
        cases.append(([row | {"version": "26.05d"}], "FDA_UNII_Code", "release_mismatch"))
        for body, property_name, error_code in cases:
            with self.subTest(body=body), self.replies([body, {"total": 0}]) as opened:
                result = self.filtered(property=property_name)
                self.assertTrue(result.is_error, result.structured_content)
                self.assertEqual(result.structured_content["error"]["code"], error_code)
                self.assertNotIn("results", result.structured_content)
                self.assertEqual(opened.call_count, 1)

    def test_invalid_scalar_filters_and_incomplete_pairs_are_refused_before_io(self):
        for changes in (
            {"property": None},
            {"propertyValue": None},
            {"property": ""},
            {"propertyValue": " "},
            {"property": ["P319"]},
            {"propertyValue": ["x"]},
            {"property": "P319,P106"},
            {"subset": "C1,C2"},
            {"subset": "C1*"},
            {"subset": "**"},
            {"subset": ["C1"]},
            {"subset": "c1"},
        ):
            with self.subTest(changes=changes), self.replies([]) as opened:
                result = self.filtered(**changes)
            self.assertTrue(result.is_error, result.structured_content)
            self.assertEqual(result.structured_content["error"]["code"], "invalid_request")
            self.assertEqual(opened.call_count, 0)

    def test_each_filter_scalar_limit_is_published_and_enforced_without_shortening(self):
        text = "x" * 1000
        subset = "C" + "1" * 999
        for field, value, catalog, echo in (
            ("property", text, self.catalog(text), self.property_echo(name=text)),
            ("propertyValue", text, self.catalog(), self.property_echo(value=text)),
            ("subset", subset, self.catalog(), self.property_echo(subset=[subset])),
        ):
            with (
                self.subTest(field=field),
                self.replies([catalog, {"total": 0, "parameters": echo}]) as opened,
            ):
                result = self.filtered(**{field: value})
            self.assertFalse(result.is_error, result.structured_content)
            key = "value" if field == "propertyValue" else field
            self.assertEqual(
                parse_qs(urlsplit(opened.call_args_list[1].args[0].full_url).query)[key], [value]
            )
            with self.replies([]) as opened:
                oversized = self.filtered(**{field: value + ("1" if field == "subset" else "x")})
            self.assertTrue(oversized.is_error, oversized.structured_content)
            self.assertEqual(oversized.structured_content["error"]["code"], "invalid_request")
            self.assertEqual(opened.call_count, 0)

    def test_filter_text_is_encoded_once_and_combined_target_is_bounded_before_catalog(self):
        value = "é & other=value / +?"
        page = {"total": 0, "parameters": self.property_echo(value=value)}
        with self.replies([self.catalog(), page]) as opened:
            result = self.filtered(propertyValue=value, query="asp", mode="typeahead")
        self.assertFalse(result.is_error, result.structured_content)
        params = parse_qs(urlsplit(opened.call_args_list[1].args[0].full_url).query)
        self.assertEqual(params["value"], [value])
        self.assertEqual(params["type"], ["startsWith"])
        for arguments, parameter in (
            ({"query": "é" * 1000, "propertyValue": "é" * 1000}, "query"),
            ({"propertyValue": "😀" * 1000}, "propertyValue"),
        ):
            with self.subTest(parameter=parameter), self.replies([self.catalog()]) as opened:
                oversized = self.filtered(**arguments)
                self.assertTrue(oversized.is_error, oversized.structured_content)
                error = oversized.structured_content["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertEqual(error["details"]["parameter"], parameter)
                self.assertIn("Encoded request target", error["message"])
                self.assertIn("Encoded request target", error["details"]["reason"])
                self.assertEqual(opened.call_count, 0)

    def test_exact_target_ceiling_counts_the_pin_page_size_and_both_selectors(self):
        # 165 fixed bytes including release, page size and both selectors; emoji costs 12 each.
        query = "😀" * 569 + "x" * 7
        selectors = {"subset": "C157225", "limit": 1000}
        page = {"total": 0, "parameters": self.property_echo(subset=["C157225"])}
        with self.replies([self.catalog(), page]):
            accepted = self.filtered(query=query, **selectors)
        self.assertFalse(accepted.is_error, accepted.structured_content)
        self.assertEqual(accepted.structured_content["totalKnown"], 0)
        uri = urlsplit(accepted.structured_content["provenance"]["sourceUri"])
        self.assertEqual(len(f"{uri.path}?{uri.query}"), 7000)

        with self.replies([self.catalog(), page]) as opened:
            refused = self.filtered(query=query + "x", **selectors)
        self.assertTrue(refused.is_error, refused.structured_content)
        error = refused.structured_content["error"]
        self.assertEqual(
            (error["code"], error["details"]["parameter"]), ("invalid_request", "query")
        )
        self.assertIn("7001", error["details"]["reason"])
        self.assertEqual(opened.call_count, 0)

    def test_catalog_and_search_attempts_are_audited_with_hashed_filters(self):
        disabled = logging.root.manager.disable
        self.addCleanup(logging.disable, disabled)
        logging.disable(logging.NOTSET)
        page = {"total": 0, "parameters": self.property_echo(subset=["C157225"])}
        with (
            self.replies([self.catalog(), page]),
            self.assertLogs("nci_sip_mcp", level="DEBUG") as logs,
        ):
            result = self.search(
                query=None, property="FDA_UNII_Code", propertyValue="R16CO5Y76E", subset="C157225"
            )
        self.assertEqual(result["totalKnown"], 0)
        events = [json.loads(record.getMessage()) for record in logs.records]
        completed = [e for e in events if e["event"] == "call_completed"]
        self.assertEqual([e["outboundRequests"] for e in completed], [2])
        diagnostic = "\n".join(logs.output)
        for text in ("FDA_UNII_Code", "R16CO5Y76E", "C157225"):
            self.assertNotIn(text, diagnostic)

    def test_property_filters_are_passed_through_for_another_terminology(self):
        catalog = [{"code": "PX", "name": "Other", "terminology": "go", "version": "1.0"}]
        row = concept("GO1", "Other concept", active=True, terminology="go", version="1.0")
        page = {"total": 1, "concepts": [row], "parameters": self.property_echo("PX", "v")}
        with self.replies([catalog, page]) as opened:
            result = self.filtered(
                terminology="go", release="1.0", property="PX", propertyValue="v"
            )
        self.assertFalse(result.is_error, result.structured_content)
        self.assertEqual(result.structured_content["results"][0]["concept"]["terminology"], "go")
        self.assertIn(
            "/metadata/go_1.0/properties?include=minimal", opened.call_args_list[0].args[0].full_url
        )
        self.assertEqual(
            parse_qs(urlsplit(opened.call_args_list[1].args[0].full_url).query)["property"], ["PX"]
        )

    def test_property_cursor_rejects_changes_to_each_selector_before_catalog_read(self):
        page = {
            "total": 2,
            "concepts": [concept("C1", active=True)],
            "parameters": self.property_echo(),
        }
        with self.replies([self.catalog(), page]):
            first = self.filtered()
        self.assertFalse(first.is_error, first.structured_content)
        cursor = first.structured_content["nextCursor"]
        for change in (
            {"property": "P319"},
            {"propertyValue": "other"},
            {"subset": "C157225"},
            {"property": None, "propertyValue": None, "query": "kinase"},
        ):
            with self.subTest(change=change), self.replies([]) as opened:
                result = self.filtered(cursor=cursor, **change)
            self.assertTrue(result.is_error, result.structured_content)
            self.assertEqual(result.structured_content["error"]["details"]["parameter"], "cursor")
            self.assertEqual(opened.call_count, 0)

    def test_registry_rejects_malformed_search_text_and_subset_before_transport(self):
        """Registry callers still get input refusals without the MCP schema."""
        page = {"total": 1, "concepts": [concept("C1", active=True)]}
        invalid_text = (
            ({"query": ["kinase"]}, "query"),
            ({"property": ["P319"], "propertyValue": "x"}, "property"),
            ({"query": None, "property": "P319", "propertyValue": 319}, "propertyValue"),
        )
        invalid_subsets = ("", " ", "c1", "C1,C2", "C1*", "**", ["C1"])
        invalid = (*invalid_text, *(({"subset": subset}, "subset") for subset in invalid_subsets))
        for arguments, parameter in invalid:
            with self.subTest(arguments=arguments), self.replies([page]) as opened:
                result = self.search(**arguments)
                self.assertIn("error", result, result)
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], parameter)
                self.assertEqual(opened.call_count, 0)
        for arguments in ({"query": "kinase"}, {"subset": "*"}, {"subset": "C157225"}):
            valid_page = page
            if "subset" in arguments:
                valid_page = page | {"parameters": {"subset": [arguments["subset"]]}}
            with self.subTest(arguments=arguments), self.replies([valid_page]) as opened:
                valid = self.search(**arguments)
                self.assertNotIn("error", valid, valid)
                self.assertEqual(valid["results"][0]["concept"]["code"], "C1")
                if "subset" in arguments:
                    params = parse_qs(urlsplit(opened.call_args[0][0].full_url).query)
                    self.assertEqual(params["subset"], [arguments["subset"]])


def reposition(value, offset):
    payload = json.loads(base64.urlsafe_b64decode(value))
    return padded_token(payload | {"offset": offset})


class SearchContinuationTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.evs.concepts = {
            "C1": concept("C1", "One", active=True, children=[{"code": "C2"}]),
            "C2": concept("C2", "Two", active=True),
        }

    def call(self, tool, **arguments):
        return invoke(
            self.context,
            tool,
            **({"terminology": "ncit", "release": "26.06e"} | arguments),
        )

    def search(self, **arguments):
        return self.call("search_concepts", **({"query": "One", "limit": 1} | arguments))

    def live_rows(self, total, rows):
        return patch.object(self.evs, "search_concepts", return_value=(total, rows), create=True)

    def retirement_metadata(self):
        return terminology_row() | {
            "metadata": {
                "retiredStatusValue": "Retired_Concept",
                "conceptStatuses": ["Retired_Concept"],
            }
        }

    def test_search_cursor_at_or_past_total_is_invalid(self):
        with self.live_rows(2, [self.evs.concepts["C1"]]):
            first = self.search()
        with self.live_rows(2, []):
            for offset in (2, 3):
                with self.subTest(offset=offset):
                    result = self.search(cursor=reposition(first["nextCursor"], offset))
                    self.assertEqual(result["error"]["code"], "invalid_request")
                    self.assertNotIn("results", result)

    def test_indexed_result_preserves_matching_field_without_top_level_provenance(self):
        activate_sample(self.local_index, self.evs.concepts.values())
        hits, total, manifest = self.context.index.search_page(
            "One", self.context.embedding_provider, 1, "vector", requested_release="26.06e"
        )
        for field in ("synonym", "definition"):
            with (
                self.subTest(field=field),
                patch.object(
                    self.context.index,
                    "search_page",
                    return_value=([replace(hits[0], matched_on=field)], total, manifest),
                ),
            ):
                result = self.search(mode="semantic")
                self.assertEqual(result["results"][0]["matchedOn"], field)
                self.assertNotIn("provenance", result)

    def test_absent_retirement_release_is_release_not_available(self):
        self.evs.rows = [self.retirement_metadata() | {"version": "other"}]
        result = self.search(retired="only")
        self.assertEqual(result["error"]["code"], "release_not_available")
        self.assertNotIn("results", result)


class IndexedSearchBoundaryTest(ServerFixture):
    def content(self, operation, **arguments):
        return invoke(self.context, operation, **pinned(**arguments))

    def index_concepts(self, concepts):
        activate_sample(self.local_index, concepts)

    def test_search_returns_all_150_hits_for_large_requested_limits(self):
        self.index_concepts([concept(f"C{i}", "Kinase", active=True) for i in range(1, 151)])
        for limit in (500, 5000):
            with self.subTest(limit=limit):
                result = self.content(
                    "search_concepts", query="Kinase", mode="semantic", limit=limit
                )
                self.assertEqual(len(result["results"]), 150)
                self.assertNotIn("nextCursor", result)

    def test_semantic_and_hybrid_search_return_different_rankings_through_mcp(self):
        # Semantic similarity favors the synonym-free enzyme label; lexical evidence
        # favors the kinase label. Neither preferred name is an exact query match.
        provider = HashingEmbeddingProvider(dimensions=2)
        self.context.embedding_provider = provider
        vectors = {
            "Kinase inhibitor": [0.0, 1.0],
            "Enzyme modulator": [1.0, 0.0],
            "Kinase": [1.0, 0.0],
        }
        with patch.object(provider, "embed", side_effect=lambda texts: [vectors[t] for t in texts]):
            activate_sample(
                open_test_index(self.settings.data_dir, provider),
                [
                    concept("C1", "Kinase inhibitor", active=True),
                    concept("C2", "Enzyme modulator", active=True),
                ],
            )
            for mode, expected in (("semantic", ["C2", "C1"]), ("hybrid", ["C1", "C2"])):
                with self.subTest(mode=mode):
                    is_error, result = self.call("search_concepts", query="Kinase", mode=mode)
                    self.assertFalse(is_error)
                    hits = result["results"]
                    self.assertEqual([hit["concept"]["code"] for hit in hits], expected)
                    self.assertGreater(hits[0]["score"], hits[1]["score"])
                    for hit in hits:
                        self.assertEqual(
                            {"sourceUri", "upstream"} & hit["concept"]["provenance"].keys(),
                            set(),
                        )

    def test_invalid_mode_cursor_and_unselectable_retirement_are_refused_with_a_usable_index(self):
        self.index_concepts([concept("C1", "Kinase", active=True)])
        options = ({"mode": "bm25"}, {"cursor": "cursor"}, {"retired": "only"})
        for option in options:
            with self.subTest(option=option):
                result = self.content(
                    "search_concepts", **({"query": "Kinase", "mode": "semantic"} | option)
                )
                self.assertIn("error", result)
                self.assertEqual(result["error"]["code"], "invalid_request")
