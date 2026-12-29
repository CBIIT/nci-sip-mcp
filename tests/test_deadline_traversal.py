"""Deadline truncation preserves verified graphs through the real MCP boundary."""

from unittest.mock import patch

from fakes import concept
from nci_sip_mcp.bounds import check_deadline, current_budget
from test_server import ServerFixture, pinned


def spend_request_budget():
    budget = current_budget()
    budget.attempts = budget.requests
    budget.check_request()


class DeadlineTraversalTest(ServerFixture):
    def test_expiry_after_verified_start_preserves_it_and_reports_each_kind(self):
        now = [0.0]
        fetch = self.evs.get_concepts_by_codes

        def spend(*args, **kwargs):
            found = fetch(*args, **kwargs)
            now[0] = 51.0
            return found

        with (
            patch("nci_sip_mcp.bounds.monotonic", side_effect=lambda: now[0]),
            patch.object(self.evs, "get_concepts_by_codes", side_effect=spend),
        ):
            failed, result = self.call(
                "get_concept_neighborhood", code="C3262", kinds=["child", "parent"]
            )
        self.assertFalse(failed)
        self.assertEqual([node["code"] for node in result["nodes"]], ["C3262"])
        self.assertEqual(result["edges"], [])
        expected = {
            "occurred": True,
            "bound": "deadline",
            "limit": 50000,
            "reached": 51000,
            "omitted": 0,
            "exact": False,
        }
        self.assertEqual(
            result["truncation"],
            expected | {"perKind": dict.fromkeys(["child", "parent"], expected)},
        )

    def test_expiry_before_a_verified_start_is_an_error_not_an_empty_graph(self):
        now = [0.0]

        def spend(*args, **kwargs):
            now[0] = 51.0
            check_deadline()

        with (
            patch("nci_sip_mcp.bounds.monotonic", side_effect=lambda: now[0]),
            patch.object(self.evs, "get_concepts_by_codes", side_effect=spend),
        ):
            failed, result = self.call("get_concept_neighborhood", code="C3262", kinds=["child"])
        self.assertTrue(failed)
        self.assertEqual(result["error"]["code"], "upstream_unavailable")
        self.assertNotIn("nodes", result)

    def test_an_answer_cut_by_the_deadline_or_request_budget_is_not_offered_for_keeping(self):
        self.evs.concepts["C3262"] = concept(
            "C3262", active=True, children=[{"code": "C1", "name": "One"}]
        )
        self.evs.concepts["C1"] = concept("C1", active=True)
        fetch = self.evs.get_concepts_by_codes
        cases = (
            ("get_concept_hierarchy", pinned(code="C3262", direction="child", depth=2)),
            ("get_concept_neighborhood", pinned(code="C3262", kinds=["child"], depth=2)),
            ("expand_cohort", {"conceptCode": "C3262", "maxDepth": 2, "release": "26.06e"}),
        )
        for tool, arguments in cases:
            cuts = [(None, 86_400_000), ("deadline", 0), ("requests", 0)]
            if tool == "get_concept_hierarchy":
                cuts.pop()  # Its page fails instead when the request budget is spent.
            for cut, expected in cuts:
                now = [0.0]

                def read(codes, *, bound=cut, clock=now, **options):
                    if bound == "deadline" and "C1" in codes:
                        clock[0] = 51.0
                    if bound == "requests" and "C1" in codes:
                        spend_request_budget()
                    return fetch(codes, **options)

                with (
                    self.subTest(tool=tool, cut=cut),
                    patch("nci_sip_mcp.bounds.monotonic", side_effect=lambda clock=now: clock[0]),
                    patch.object(self.evs, "get_concepts_by_codes", side_effect=read),
                ):
                    result = self.session(
                        lambda client, name=tool, given=arguments: client.call_tool(name, given)
                    )
                    self.assertFalse(result.is_error, result.structured_content)
                    bound = result.structured_content["truncation"].get("bound")
                    self.assertEqual(bound, cut)
                    self.assertEqual(result.meta["ttlMs"], expected)

    def test_a_request_cut_behind_an_earlier_bound_is_not_offered_for_keeping(self):
        codes = [f"C{number}" for number in range(1, 120)]
        self.evs.concepts["C3262"] = concept(
            "C3262", active=True, children=[{"code": code, "name": code} for code in codes]
        )
        self.evs.concepts |= {code: concept(code, active=True) for code in codes}
        fetch = self.evs.get_concepts_by_codes
        for cut, expected in ((False, 86_400_000), (True, 0)):

            def read(batch, *, spent=cut, **options):
                if spent and "C60" in batch:
                    spend_request_budget()
                return fetch(batch, **options)

            arguments = pinned(code="C3262", kinds=["child"], maxNodes=100)
            with (
                self.subTest(cut=cut),
                patch.object(self.evs, "get_concepts_by_codes", side_effect=read),
            ):
                result = self.session(
                    lambda client, given=arguments: client.call_tool(
                        "get_concept_neighborhood", given
                    )
                )
                self.assertFalse(result.is_error, result.structured_content)
                self.assertEqual(result.structured_content["truncation"]["bound"], "nodes")
                self.assertEqual(len(result.structured_content["nodes"]), 51 if cut else 100)
                self.assertEqual(result.meta["ttlMs"], expected)

    def test_hierarchy_deadline_preserves_available_nodes_without_a_cursor(self):
        self.evs.concepts["C3262"] = concept(
            "C3262",
            active=True,
            children=[{"code": "C1", "name": "One"}, {"code": "C2", "name": "Two"}],
        )
        self.evs.concepts.update(
            {"C1": concept("C1", active=True), "C2": concept("C2", active=True)}
        )
        now = [0.0]
        fetch = self.evs.get_concepts_by_codes
        calls = []
        expiry_batch = 2

        def spend(codes, **kwargs):
            calls.append(codes)
            if len(calls) == expiry_batch:
                now[0] = 51.0
            return fetch(codes, **kwargs)

        with (
            patch("nci_sip_mcp.bounds.monotonic", side_effect=lambda: now[0]),
            patch.object(self.evs, "get_concepts_by_codes", side_effect=spend),
        ):
            failed, result = self.call(
                "get_concept_hierarchy", code="C3262", direction="child", depth=2, limit=1
            )
        self.assertFalse(failed, result)
        self.assertEqual(len(result["nodes"]), 1)
        self.assertEqual(result["truncation"]["bound"], "deadline")
        self.assertNotIn("nextCursor", result)

    def test_expiry_while_counting_deeper_links_keeps_the_children_already_verified(self):
        self.evs.concepts |= {
            "C3262": concept("C3262", active=True, children=[{"code": "C1", "name": "One"}]),
            "C1": concept("C1", active=False, children=[{"code": "C2", "name": "Two"}]),
        }
        now = [0.0]
        fetch = self.evs.get_concepts_by_codes

        def spend(codes, **kwargs):
            found = fetch(codes, **kwargs)
            if "C1" in codes:
                now[0] = 51.0  # The children are verified; only the depth check is left.
            return found

        with (
            patch("nci_sip_mcp.bounds.monotonic", side_effect=lambda: now[0]),
            patch.object(self.evs, "get_concepts_by_codes", side_effect=spend),
        ):
            failed, result = self.call(
                "get_concept_hierarchy", code="C3262", direction="child", depth=1
            )
        self.assertFalse(failed, result)
        self.assertEqual(
            [(node["code"], node["active"]) for node in result["nodes"]], [("C1", False)]
        )
        provenance = result["nodes"][0]["provenance"]
        self.assertEqual(provenance["depth"], 1)
        self.assertEqual(provenance["relationship"]["kind"], "child")
        self.assertEqual(result["truncation"]["bound"], "deadline")
        self.assertNotIn("nextCursor", result)
