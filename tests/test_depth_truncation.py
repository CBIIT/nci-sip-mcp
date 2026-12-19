import unittest
from unittest.mock import patch

from fakes import FakeEVS, concept
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.evs import EVSResponseError
from test_bounds import BudgetEVS, BudgetHub
from test_traversal import child, codes, descendant, related, walk


class DepthTruncationTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(correlated("depth-test"))

    def test_final_child_lists_distinguish_completion_from_continuation(self):
        cases = (((), None), (("C1",), None), (("C2",), None), ((), 2), (("C3",), 2))
        for targets, max_nodes in cases:
            with self.subTest(targets=targets, max_nodes=max_nodes):
                client = FakeEVS(
                    [
                        concept("C1", children=[child("C2")]),
                        concept("C2", children=[child(target) for target in targets]),
                    ]
                )
                limits = {} if max_nodes is None else {"max_nodes": max_nodes}
                result = walk(client, max_depth=1, edge_types=["child"], **limits)
                if max_nodes is None:
                    self.assertEqual(result.truncation.to_dict(), {"occurred": False})
                    self.assertEqual(codes(result), ["C1", "C2"])
                self.assertEqual(client.includes, ["minimal,children", "minimal,children"])
                if max_nodes is not None:
                    self.assertEqual(result.truncation.occurred, bool(targets))

    def test_hierarchy_edges_have_one_kind_despite_unrelated_upstream_type_fields(self):
        client = FakeEVS(
            [
                concept(
                    "C1",
                    children=[child("C2") | {"type": "first"}, child("C2") | {"type": "second"}],
                ),
                concept("C2"),
            ]
        )
        result = walk(client, max_depth=1, edge_types=["child"], relationship_names=["Some_Role"])
        self.assertEqual(codes(result), ["C1", "C2"])
        self.assertEqual([edge.relationship_name for edge in result.edges], [""])
        self.assertFalse(result.truncation.occurred)

    def test_depth_counts_distinct_unseen_targets_and_preserves_kind_counts(self):
        client = FakeEVS(
            [
                concept("C1", children=[child("C2"), child("C3")]),
                concept("C2", children=[child("C4"), child("C4")], roles=[related("r", "C4")]),
                concept("C3", children=[child("C4"), child("C5"), child("C1")]),
            ]
        )
        result = walk(client, max_depth=1, edge_types=["child", "role"])
        cut = result.truncation.to_dict()
        self.assertEqual(
            {k: cut[k] for k in ("bound", "limit", "reached", "omitted", "exact")},
            {"bound": "depth", "limit": 1, "reached": 1, "omitted": 2, "exact": False},
        )
        self.assertEqual(cut["perKind"]["child"]["omitted"], 2)
        self.assertEqual(cut["perKind"]["role"]["omitted"], 1)
        self.assertEqual(codes(result), ["C1", "C2", "C3"])

    def test_check_only_follows_selected_kinds_and_relationship_names(self):
        client = FakeEVS(
            [
                concept("C1", roles=[related("kept", "C2")]),
                concept("C2", roles=[related("ignored", "C3")], children=[child("C4")]),
            ]
        )
        result = walk(client, max_depth=1, edge_types=["role"], relationship_names=["kept"])
        self.assertFalse(result.truncation.occurred)
        self.assertEqual(client.includes, ["minimal,roles", "minimal,roles"])

    def test_clamped_depth_names_the_applied_limit_and_does_not_emit_the_next_level(self):
        client = FakeEVS([concept(f"C{i}", children=[child(f"C{i + 1}")]) for i in range(1, 7)])
        result = walk(client, max_depth=99, edge_types=["child"])
        self.assertEqual((result.truncation.bound, result.truncation.limit), ("depth", 4))
        self.assertEqual((result.truncation.reached, result.truncation.omitted), (4, 1))
        self.assertEqual(codes(result), ["C1", "C2", "C3", "C4", "C5"])

    def test_request_bound_on_the_check_is_reported_without_guessing_continuation(self):
        client = BudgetEVS(
            [
                concept("C1", children=[child("C2")]),
                concept("C2", children=[child("C3")]),
            ]
        )
        result = walk(client, max_depth=1, edge_types=["child"], requests=1)
        self.assertEqual((result.truncation.bound, result.truncation.reached), ("requests", 1))
        self.assertFalse(result.truncation.exact)
        self.assertEqual(len(client.calls), 1)

    def test_depth_found_in_an_earlier_batch_wins_over_later_request_exhaustion(self):
        client = BudgetEVS(
            [
                concept("C1", children=[child("C2"), child("C3")]),
                concept("C2", children=[child("C4")]),
                concept("C3"),
            ]
        )
        with patch("nci_sip_mcp.traversal.BATCH_SIZE", 1):
            result = walk(client, max_depth=1, edge_types=["child"], requests=2)
        self.assertEqual((result.truncation.bound, result.truncation.omitted), ("depth", 1))
        self.assertEqual(len(client.calls), 2)
        self.assertFalse(result.truncation.exact)

    def test_only_kinds_without_a_prior_cut_are_checked(self):
        client = FakeEVS(
            [
                concept("C1", children=[child("C2"), child("C3")], roles=[related("r", "C4")]),
                concept("C2", children=[child("C5")]),
                concept("C4", roles=[related("r", "C6")]),
            ]
        )
        result = walk(client, max_depth=1, edge_types=["child", "role"], budget_per_kind=1)
        self.assertEqual(client.includes, ["minimal,children,roles", "minimal,roles"])
        cuts = result.truncation.to_dict()["perKind"]
        self.assertEqual(cuts["child"]["bound"], "kind_budget")
        self.assertEqual((cuts["role"]["bound"], cuts["role"]["omitted"]), ("depth", 1))

    def test_an_oversized_check_keeps_an_earlier_kind_cut(self):
        client = BudgetHub(
            [
                concept("C1", children=[child("C2"), child("C3")]),
                concept("C2", roles=[related("r", "C4")]),
            ]
        )
        result = walk(client, max_depth=1, edge_types=["child", "role"], budget_per_kind=1)
        cuts = result.truncation.to_dict()["perKind"]
        self.assertEqual(result.truncation.bound, "kind_budget")
        self.assertEqual(cuts["child"]["bound"], "kind_budget")
        self.assertEqual(cuts["role"]["bound"], "upstream_cap")
        self.assertFalse(cuts["role"]["exact"])

    def test_final_forward_lists_are_checked_beside_unknown_inverse_continuation(self):
        cases = (
            (
                "inverse_association",
                "inverseAssociations",
                [
                    concept("C1", children=[child("C2")], inverseAssociations=[related("a", "C3")]),
                    concept("C2", children=[child("C4")]),
                    concept("C3"),
                ],
            ),
            (
                "inverse_role",
                "inverseRoles",
                [
                    concept("C1", children=[child("C2")]),
                    concept("C2", inverseRoles=[related("r", "C3")]),
                ],
            ),
        )
        for kind, include, concepts in cases:
            with self.subTest(kind=kind):
                client = FakeEVS(concepts)
                result = walk(client, direction="both", max_depth=1, edge_types=["child", kind])
                cuts = result.truncation.to_dict()["perKind"]
                inverse = cuts[kind]
                if kind == "inverse_association":
                    self.assertEqual(cuts["child"]["omitted"], 1)
                    self.assertEqual(inverse["omitted"], 0)
                    self.assertEqual(inverse["bound"], "depth")
                    self.assertFalse(inverse["exact"])
                else:
                    self.assertEqual(cuts["child"], {"occurred": False})
                    self.assertEqual(
                        (inverse["bound"], inverse["omitted"], inverse["exact"]),
                        ("depth", 0, False),
                    )
                self.assertEqual(
                    client.includes, [f"minimal,children,{include}", "minimal,children"]
                )

    def test_descendant_continuation_uses_only_the_final_child_lists(self):
        client = FakeEVS(
            [
                concept("C1"),
                concept("C2", children=[child("C3")]),
            ],
            descendants={"C1": [{"code": "C2", "name": "Two", "level": 1}]},
        )
        result = walk(client, max_depth=1, edge_types=["descendant"])
        self.assertEqual(client.includes, ["minimal", "minimal,children"])
        self.assertEqual((result.truncation.bound, result.truncation.omitted), ("depth", 1))
        self.assertEqual(codes(result), ["C1", "C2"])

    def test_an_oversized_final_frontier_is_an_upstream_cap_not_a_depth_claim(self):
        client = BudgetHub(
            [
                concept("C1", children=[child("C2")]),
                concept("C2", children=[child("C3")]),
            ]
        )
        result = walk(client, max_depth=1, edge_types=["child"])
        self.assertEqual(result.truncation.bound, "upstream_cap")
        self.assertEqual(result.truncation.omitted, 1)
        self.assertFalse(result.truncation.exact)
        self.assertIn("C2", result.concepts)

    def test_a_node_cut_skips_the_final_frontier_even_for_a_hub(self):
        for client_type in (FakeEVS, BudgetHub):
            with self.subTest(client=client_type.__name__):
                client = client_type(
                    [
                        concept("C1", children=[child("C2"), child("C3")]),
                        concept("C2", children=[child("C4")]),
                    ]
                )
                result = walk(client, max_depth=1, edge_types=["child"], max_nodes=2)
                self.assertEqual(result.truncation.bound, "nodes")
                self.assertEqual(result.truncation.omitted, 1)
                self.assertEqual(client.includes, ["minimal,children"])
                if client_type is BudgetHub:
                    self.assertFalse(result.truncation.exact)
                    self.assertNotIn("C2", result.concepts)

    def test_a_missing_or_unrequested_final_concept_is_not_a_leaf(self):
        root = concept("C1", children=[child("C2")])
        for answer in ([], [concept("C9")]):
            with (
                self.subTest(answer=answer),
                patch.object(FakeEVS, "get_concepts_by_codes", side_effect=[[root], answer]),
                self.assertRaises(EVSResponseError) as raised,
            ):
                walk(FakeEVS(), max_depth=1, edge_types=["child"])
            self.assertIn("EVS", str(raised.exception))

    def test_multiple_seeds_at_depth_zero_are_already_seen_even_across_batches(self):
        client = FakeEVS(
            [
                concept("C1", children=[child("C2")]),
                concept("C2", children=[child("C1")]),
            ]
        )
        with patch("nci_sip_mcp.traversal.BATCH_SIZE", 1):
            result = walk(client, start_codes=["C1", "C2"], max_depth=0, edge_types=["child"])
        self.assertEqual(result.truncation.to_dict(), {"occurred": False})
        self.assertEqual(codes(result), ["C1", "C2"])


class FinalFrontierBoundsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(correlated("final-frontier"))

    def test_final_fetch_caps_preserve_an_earlier_kind_budget(self):
        concepts = [
            concept("C1", roles=[related("r", "C3"), related("r", "C4")]),
            concept("C2"),
            concept("C3"),
        ]
        descendants = {"C1": [descendant("C2", 1)]}
        for client, requests, bound in (
            (BudgetEVS(concepts, descendants=descendants), 2, "requests"),
            (BudgetHub(concepts, descendants=descendants), 200, "upstream_cap"),
        ):
            with self.subTest(bound=bound):
                result = walk(
                    client,
                    max_depth=1,
                    edge_types=["descendant", "role"],
                    budget_per_kind=1,
                    requests=requests,
                )
                records = result.truncation.to_dict()["perKind"]
                self.assertEqual(records["role"]["bound"], "kind_budget")
                self.assertEqual(records["descendant"].get("bound"), bound)
                self.assertEqual(result.truncation.bound, "kind_budget")

    def test_descendant_continuation_is_unknown_only_at_the_final_frontier(self):
        for depth, expected in ((1, True), (2, False)):
            with self.subTest(depth=depth):
                client = FakeEVS(
                    [concept("C1", children=[child("C2")], roles=[related("r", "C3")])]
                )
                result = walk(
                    client,
                    max_depth=depth,
                    max_edges=1,
                    edge_types=["child", "role", "descendant"],
                )
                record = result.truncation.to_dict()["perKind"]["descendant"]
                self.assertEqual(record["occurred"], expected)

    def test_inverse_only_walk_reports_unknown_only_for_a_nonempty_final_frontier(self):
        cases = (
            (2, concept("C1"), {"occurred": False}, ["C1"]),
            (
                1,
                concept("C1", inverseRoles=[related("r", "C2")]),
                {
                    "occurred": True,
                    "bound": "depth",
                    "limit": 1,
                    "reached": 1,
                    "omitted": 0,
                    "exact": False,
                },
                None,
            ),
        )
        for max_depth, seed, expected, expected_nodes in cases:
            with self.subTest(max_depth=max_depth):
                client = FakeEVS([seed])
                result = walk(
                    client, direction="in", max_depth=max_depth, edge_types=["inverse_role"]
                )
                self.assertEqual(client.includes, ["minimal,inverseRoles"])
                self.assertEqual(result.truncation.to_dict(), expected)
                if expected_nodes is not None:
                    self.assertEqual([node.code for node in result.nodes], expected_nodes)
