import json
import tracemalloc
from unittest.mock import patch

from fakes import FakeResponse, concept, release, terminology_row
from nci_sip_mcp import cursor as cursors
from nci_sip_mcp.bounds import Budget, current_budget
from nci_sip_mcp.evs import EVSClient, EVSReleaseNotFoundError
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.traffic_identity import product_user_agent
from test_search_paging import reposition
from test_server import ServerFixture, pinned
from test_traversal import HubEVS


class HierarchyPagingTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.evs.concepts = {
            "C1": concept("C1", active=True, children=[{"code": f"C{i}"} for i in range(2, 6)]),
            **{f"C{i}": concept(f"C{i}", active=True) for i in range(2, 6)},
        }

    def page(self, **arguments):
        return invoke(
            self.context,
            "get_concept_hierarchy",
            **(
                {
                    "terminology": "ncit",
                    "release": "26.06e",
                    "code": "C1",
                    "direction": "child",
                    "limit": 2,
                }
                | arguments
            ),
        )

    def test_historical_pages_continue_without_discovery_and_end_without_cursor(self):
        self.evs.release = release("new")
        first = self.page()
        self.assertIn("nextCursor", first)
        second = self.page(cursor=first["nextCursor"])
        self.assertEqual(
            [[node["code"] for node in page["nodes"]] for page in (first, second)],
            [["C2", "C3"], ["C4", "C5"]],
        )
        self.assertNotIn("nextCursor", second)
        self.assertEqual(first["truncation"], {"occurred": False})
        self.assertNotIn("get_terminologies", [call[0] for call in self.evs.calls])

    def test_the_leaf_flag_of_a_node_does_not_depend_on_the_page_size(self):
        leaf = {"C2": True, "C3": False, "C4": True, "C5": False}
        for code, flag in leaf.items():
            self.evs.concepts[code]["leaf"] = flag
        for limit in (2, 4, 100):
            for depth in (1, 2):
                with self.subTest(limit=limit, depth=depth):
                    nodes = self.page(limit=limit, depth=depth)["nodes"]
                    self.assertEqual(
                        [node.get("leaf") for node in nodes], [leaf[node["code"]] for node in nodes]
                    )

    def test_neighbourhood_nodes_carry_the_leaf_flag_only_where_evs_gives_it(self):
        self.evs.concepts["C2"]["leaf"] = False
        arguments = pinned(code="C1", kinds=["child"])
        nodes = invoke(self.context, "get_concept_neighborhood", **arguments)["nodes"]
        self.assertEqual([(n["code"], n["leaf"]) for n in nodes if "leaf" in n], [("C2", False)])

    def test_withdrawn_cursor_resolves_current_only_after_pinned_failure(self):
        first = self.page()
        self.evs.release = release("new")
        self.evs.errors["get_concepts_by_codes"] = EVSReleaseNotFoundError("withdrawn")
        second = self.page(cursor=first["nextCursor"])
        self.assertEqual(second["error"]["code"], "cursor_expired")
        self.assertEqual(
            second["error"]["details"], {"cursorRelease": "26.06e", "currentRelease": "new"}
        )
        self.assertEqual(self.evs.calls[-1], ("get_terminologies", "ncit", (True, "monthly")))
        self.assertEqual(self.page()["error"]["code"], "release_not_available")

    def test_cursor_rejects_changed_applied_arguments_before_network(self):
        first = self.page()
        for changed in (
            {"limit": 3},
            {"depth": 2},
            {"code": "C2"},
            {"direction": "parent"},
            {"release": "new"},
            {"terminology": "other"},
        ):
            with self.subTest(changed=changed):
                if "terminology" in changed:
                    for raw in self.evs.concepts.values():
                        raw["terminology"] = changed["terminology"]
                self.evs.calls.clear()
                result = self.page(cursor=first["nextCursor"], **changed)
                self.assertEqual(self.evs.calls, [])
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertEqual(result["error"]["details"]["parameter"], "cursor")

    def test_invalid_positions_cannot_be_used_to_claim_an_empty_last_page(self):
        arguments = {
            "terminology": "ncit",
            "release": "26.06e",
            "code": "C1",
            "direction": "child",
            "depth": 1,
            "limit": 2,
        }
        for offset in (-1, 0, True, 100):
            with self.subTest(offset=offset):
                result = self.page(cursor=cursors.encode(arguments, offset))
                self.assertEqual(result["error"]["code"], "invalid_request")
                self.assertNotIn("nodes", result)

    def test_replay_exhaustion_before_or_after_seed_refuses_the_page(self):
        first = self.page()
        fetch = self.evs.get_concepts_by_codes

        def counted(*args, **kwargs):
            current_budget().request()
            return fetch(*args, **kwargs)

        for phase, budget in (
            ("before-seed", Budget(paged=True)),
            ("partial-replay", Budget(requests=1, paged=True)),
        ):
            if phase == "before-seed":
                budget.attempts = budget.requests
            with (
                self.subTest(phase=phase),
                patch("nci_sip_mcp.content.Budget", return_value=budget),
                patch.object(self.evs, "get_concepts_by_codes", side_effect=counted),
            ):
                result = self.page(cursor=first["nextCursor"])
                self.assertIn("error", result)
                self.assertEqual(result["error"]["code"], "bound_exceeded")
                self.assertEqual(result["error"]["details"]["bound"], "requests")
                self.assertIn("narrow", result["error"]["message"].lower())
                self.assertNotIn("nodes", result)

    def test_other_terminology_codes_survive_cursor_and_provenance_encoding(self):
        children = ["B/C?", "name #2"]
        self.evs.concepts = {
            code: concept(code, active=True, terminology="other") for code in ["A/B", *children]
        }
        self.evs.concepts["A/B"]["children"] = [{"code": code} for code in children]
        first = self.page(terminology="other", code="A/B", limit=1)
        second = self.page(terminology="other", code="A/B", limit=1, cursor=first["nextCursor"])
        self.assertEqual(
            [node["code"] for page in (first, second) for node in page["nodes"]], children
        )
        self.assertEqual(
            [page["nodes"][0]["provenance"]["sourceUri"] for page in (first, second)],
            ["https://evs.test/api/v1/concept/other_26.06e?list=A%2FB&include=minimal%2Cchildren"]
            * 2,
        )

    def test_page_window_does_not_hide_a_later_upstream_cap(self):
        self.context.evs = HubEVS(list(self.evs.concepts.values()))
        self.context.evs.hubs = frozenset({"C2"})
        result = self.page(limit=1, depth=2)
        self.assertEqual([node["code"] for node in result["nodes"]], ["C2"])
        self.assertIn("nextCursor", result)
        self.assertEqual(result["truncation"]["bound"], "upstream_cap")
        self.assertEqual(result["truncation"]["omitted"], 1)

    def test_a_full_page_reports_no_depth_cut_for_a_concept_that_is_within_the_depth(self):
        # C4 is a child of C1, so within depth 1, and is met again below C2.
        self.evs.concepts["C1"]["children"] = [{"code": f"C{i}"} for i in (2, 3, 4)]
        self.evs.concepts["C2"]["children"] = [{"code": "C4"}]
        first = self.page(limit=1)
        self.assertEqual([node["code"] for node in first["nodes"]], ["C2"])
        self.assertIn("nextCursor", first)
        self.assertEqual(first["truncation"], {"occurred": False})

    def test_shared_descendants_and_cycles_are_not_repeated_across_pages(self):
        self.evs.concepts["C2"]["children"] = [{"code": "C5"}, {"code": "C1"}]
        self.evs.concepts["C3"]["children"] = [{"code": "C5"}]
        first = self.page(depth=2)
        second = self.page(depth=2, cursor=first["nextCursor"])
        self.assertEqual(
            [node["code"] for page in (first, second) for node in page["nodes"]],
            ["C2", "C3", "C4", "C5"],
        )
        self.assertNotIn("nextCursor", second)

    def test_large_hierarchy_clamps_both_directions_and_continues_at_the_limit(self):
        page_limit = 1000
        for direction, relation, limit, pinned_release in (
            ("child", "children", 1001, None),
            ("parent", "parents", 1001, None),
            ("child", "children", page_limit, "26.06e"),
        ):
            with self.subTest(direction=direction, limit=limit):
                children = [f"C{i}" for i in range(2, 1003)]
                self.evs.concepts = {code: concept(code, active=True) for code in children}
                self.evs.concepts["C1"] = concept(
                    "C1", active=True, **{relation: [{"code": code} for code in children]}
                )
                first = self.page(direction=direction, limit=limit, release=pinned_release)
                self.assertEqual(len(first["nodes"]), page_limit)
                self.assertIn("nextCursor", first)
                if limit == page_limit:
                    last = self.page(
                        direction=direction,
                        limit=limit,
                        release=pinned_release,
                        cursor=first["nextCursor"],
                    )
                    self.assertEqual([node["code"] for node in last["nodes"]], ["C1002"])
                    self.assertNotIn("nextCursor", last)

    def test_cursor_binds_the_applied_depth_for_both_directions(self):
        for direction, relation in (("child", "children"), ("parent", "parents")):
            self.evs.concepts = {
                "C1": concept("C1", active=True, **{relation: [{"code": "C2"}, {"code": "C3"}]}),
                "C2": concept("C2", active=True),
                "C3": concept("C3", active=True),
            }
            for initial, applied in (({}, 1), ({"release": None, "depth": 99}, 4)):
                with self.subTest(direction=direction, applied=applied):
                    arguments = {"direction": direction, "limit": 1} | initial
                    first = self.page(**arguments)
                    continued = self.page(
                        **(arguments | {"depth": applied, "cursor": first["nextCursor"]})
                    )
                    self.assertNotIn("error", continued)
                    self.assertEqual([node["code"] for node in continued["nodes"]], ["C3"])

    def test_a_far_cursor_position_does_not_keep_the_whole_hierarchy_in_memory(self):
        # 100 children with the same 1,000 targets each: 100,000 edges to 1,100 concepts.
        targets = [{"code": f"C{number}", "name": "Target"} for number in range(1000, 2000)]
        middle = [{"code": f"C{number}", "name": "Middle"} for number in range(2, 102)]
        self.evs.concepts = {
            "C1": concept("C1", active=True, children=middle),
            **{item["code"]: concept(item["code"], active=True) for item in targets},
            **{
                item["code"]: concept(item["code"], active=True, children=targets)
                for item in middle
            },
        }
        arguments = {"depth": 2, "limit": 2}
        first = self.page(**arguments)
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        last = self.page(**arguments, cursor=reposition(first["nextCursor"], 1098))
        peak = tracemalloc.get_traced_memory()[1]
        self.assertEqual([node["code"] for node in last["nodes"]], ["C1998", "C1999"])
        self.assertNotIn("nextCursor", last)
        self.assertLess(peak, 60_000_000)


class HierarchyContinuationTest(ServerFixture):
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

    def hierarchy(self, **arguments):
        return self.call(
            "get_concept_hierarchy",
            **({"code": "C1", "direction": "child", "limit": 1} | arguments),
        )

    def test_hierarchy_cursor_at_total_is_invalid(self):
        self.evs.concepts["C1"]["children"].append({"code": "C3"})
        self.evs.concepts["C3"] = concept("C3", active=True)
        first = self.hierarchy()
        result = self.hierarchy(cursor=reposition(first["nextCursor"], 2))
        self.assertEqual(result["error"]["code"], "invalid_request")
        self.assertNotIn("nodes", result)


class HierarchyDefaultsTest(ServerFixture):
    def content(self, operation, **arguments):
        return invoke(self.context, operation, **pinned(**arguments))

    def children(self, count):
        targets = [{"code": f"C{i}", "name": str(i)} for i in range(2, count + 2)]
        self.evs.concepts = {item["code"]: concept(item["code"], active=True) for item in targets}
        self.evs.concepts["C1"] = concept("C1", active=True, children=targets)

    def test_hierarchy_default_depth_is_one_and_large_depth_clamps_to_four(self):
        for direction, relation in (("child", "children"), ("parent", "parents")):
            with self.subTest(direction=direction):
                self.evs.concepts = {
                    f"C{i}": concept(f"C{i}", active=True, **{relation: [{"code": f"C{i + 1}"}]})
                    for i in range(1, 7)
                }
                default = self.content("get_concept_hierarchy", code="C1", direction=direction)
                self.assertEqual([node["code"] for node in default["nodes"]], ["C2"])
                result = self.content(
                    "get_concept_hierarchy", code="C1", direction=direction, depth=9
                )
                self.assertEqual(
                    [node["code"] for node in result["nodes"]], ["C2", "C3", "C4", "C5"]
                )
                self.assertEqual(result["truncation"]["limit"], 4)
                self.assertEqual(result["truncation"]["bound"], "depth")

    def test_hierarchy_default_limit_allows_one_hundred_fifty_children(self):
        self.children(150)
        result = self.content("get_concept_hierarchy", code="C1", direction="child")
        self.assertIn("nodes", result)
        self.assertEqual(len(result["nodes"]), 150)
        self.assertEqual(result["truncation"], {"occurred": False})


class HierarchyLinkIdentityTest(ServerFixture):
    """A compact link may omit its release; one that names another release is not the pin's."""

    def setUp(self):
        super().setUp()
        self.context.evs = EVSClient(
            "https://evs.invalid", max_attempts=1, user_agent=product_user_agent()
        )

    def replies(self, *bodies):
        return patch(
            "nci_sip_mcp.http_client._open",
            side_effect=[FakeResponse(json.dumps(body).encode()) for body in bodies],
        )

    def test_a_link_of_another_release_or_terminology_never_reaches_the_answer(self):
        cases = (
            ({}, None),
            ({"version": "26.06e", "terminology": "ncit"}, None),
            ({"version": "26.05e"}, "release_mismatch"),
            ({"terminology": "other"}, "upstream_unavailable"),
        )
        for direction, key in (("child", "children"), ("parent", "parents")):
            for identity, code in cases:
                link = {"code": "C2", "name": "Two"} | identity
                bodies = (
                    [concept("C1", active=True, **{key: [link]})],
                    [concept("C2", active=True)],
                )
                with self.subTest(direction=direction, identity=identity), self.replies(*bodies):
                    failed, result = self.call(
                        "get_concept_hierarchy", code="C1", direction=direction
                    )
                    if code is None:
                        self.assertFalse(failed, result)
                        self.assertEqual([node["code"] for node in result["nodes"]], ["C2"])
                    else:
                        self.assertTrue(failed, result)
                        self.assertEqual(result["error"]["code"], code)
                        self.assertNotIn("nodes", result)

    def test_a_descendant_of_another_release_never_reaches_the_walk(self):
        for identity, code in (
            ({}, None),
            ({"version": "26.06e"}, None),
            ({"version": "26.05e"}, "release_mismatch"),
        ):
            row = {"code": "C2", "name": "Two", "level": 1} | identity
            bodies = (
                [terminology_row()],
                [concept("C1", active=True)],
                [row],
                [concept("C2", active=True)],
            )
            with self.subTest(identity=identity), self.replies(*bodies):
                result = invoke(
                    self.context, "traverse", ["C1"], max_depth=1, edge_types=["descendant"]
                )
                if code is None:
                    self.assertEqual([edge["target_code"] for edge in result["edges"]], ["C2"])
                else:
                    self.assertIn("error", result, result)
                    self.assertEqual(result["error"]["code"], code)
                    self.assertNotIn("edges", result)
