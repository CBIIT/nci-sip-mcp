import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from index_cases import build_ids, inactive_build, judged

from fakes import captured, concept, records, release, terminology_row
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.evs import EVSClient, EVSReleaseMismatchError, EVSResponseError
from nci_sip_mcp.index_adapter import SqliteStore, manifest_record
from nci_sip_mcp.indexing import SemanticIndex, full_build
from nci_sip_mcp.invocation import IndexCompatibilityError, IndexEvaluationError, IndexStorageError
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.release import ReleaseContext
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evs_client import FakeResponse
from test_server import ServerFixture

PRODUCTION_SET = "nci_sip_mcp.indexing.production_set"


class FullBuildTest(ServerFixture):
    def setUp(self):
        super().setUp()
        invoke(self.context, "index_codes", ["C3262"])
        self.active = self.context.index.get_active_manifest()
        self.stored = build_ids(self.local_index)
        self.context.evs = EVSClient(
            "https://evs.invalid", max_attempts=1, user_agent=product_user_agent()
        )
        self.release = ReleaseContext("ncit", "monthly", "26.06e", None, "ncit_26.06e")

    def build_pages(self, pages):
        replies = [FakeResponse(json.dumps(page).encode()) for page in pages]
        with patch("nci_sip_mcp.http_client._open", side_effect=replies) as opened:
            result, self.null_lists = full_build(self.context, self.release)
        return result, [call.args[0].full_url for call in opened.call_args_list]

    def test_all_pages_reconcile_before_inactive_build_and_progress_is_aggregated(self):
        first = [concept(f"C{number}") for number in range(1, 1001)]
        last = concept("C1001", active=False)
        with captured() as stream:
            built, urls = self.build_pages(
                [
                    {"total": 1001, "concepts": first},
                    {"total": 1001, "concepts": [last]},
                ]
            )
        self.assertEqual(built.counts.records, 1001)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)
        self.assertEqual(len(urls), 2)
        self.assertTrue(all("/ncit_26.06e/search?" in url for url in urls))
        self.assertEqual(
            [parse_qs(urlsplit(url).query) for url in urls],
            [
                {
                    "include": ["summary,definitions,synonyms,properties"],
                    "pageSize": ["1000"],
                    "fromRecord": [offset],
                }
                for offset in ("0", "1000")
            ],
        )
        progress = records(stream, "index_download_progress")
        self.assertEqual([(row["pages"], row["concepts"]) for row in progress], [(2, 1001)])
        (embedding_progress,) = records(stream, "index_embedding_progress")
        self.assertEqual(
            (
                embedding_progress["build_id"],
                embedding_progress["concepts"],
            ),
            (built.build_id, 1001),
        )
        self.assertEqual(built.kind, "production")
        with self.assertRaisesRegex(IndexEvaluationError, "not passed an evaluation"):
            self.local_index.activate(built.build_id)
        self.local_index.evaluate(built.build_id, judged("C1001", last["name"]))
        self.local_index.activate(built.build_id)
        self.assertFalse(self.context.index.get_concept_snapshot("C1001")[1].raw["active"])

    def test_shifted_page_duplicate_and_missing_concept_reject_before_database_write(self):
        first = [concept(f"C{number}") for number in range(1, 1001)]
        for total, row, reason in (
            (1001, first[-1], "duplicate"),
            (1002, concept("C1001"), "total changed"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(EVSResponseError, reason):
                    self.build_pages(
                        [{"total": 1001, "concepts": first}, {"total": total, "concepts": [row]}]
                    )
                self.assertEqual(build_ids(self.local_index), self.stored)

    def test_invalid_totals_and_page_shapes_leave_active_untouched(self):
        pages = [
            {"total": value, "concepts": [concept("C1")]} for value in (None, True, 0, -1, "1")
        ]
        pages.extend(
            [
                {"total": 0, "concepts": []},
                {"total": 1},
                {"total": 1, "concepts": [None]},
                {"total": 2, "concepts": [concept("C1")]},
                {"total": 1, "concepts": [concept("C1"), concept("C2")]},
                {"total": 1, "concepts": [concept("")]},
                {"total": 1, "concepts": [concept("invalid")]},
                {"total": 1, "concepts": [concept("C1", " ")]},
            ]
        )
        for page in pages:
            with self.subTest(page=page), self.assertRaises(EVSResponseError):
                self.build_pages([page])
        self.assertEqual(build_ids(self.local_index), self.stored)

    def test_malformed_evidence_in_row_65_leaves_no_build_or_written_rows(self):
        first = [concept(f"C{number}") for number in range(1, 65)]
        for field, evidence in (
            ("synonyms", [{"name": {"text": "not a string"}}]),
            ("definitions", [{"definition": 42}]),
            ("synonyms", [None]),
            ("definitions", [None]),
            ("synonyms", {}),
            ("definitions", ""),
            ("properties", False),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(EVSResponseError, field):
                self.build_pages(
                    [
                        {
                            "total": 65,
                            "concepts": [*first, concept("C65") | {field: evidence}],
                        }
                    ]
                )
        self.assertEqual(build_ids(self.local_index), self.stored)

    def test_full_build_preserves_raw_falsy_evidence_but_only_indexes_usable_text(self):
        ignored = (None, 0, False, [], {})
        evidence = {
            "synonyms": [{"name": "Alias"}, *({"name": value} for value in ignored)],
            "definitions": [{"definition": "Body"}, *({"definition": value} for value in ignored)],
        }
        raw = concept("C65", "Preferred") | evidence
        first = [concept(f"C{number}") for number in range(1, 65)]

        built, _ = self.build_pages([{"total": 65, "concepts": [*first, raw]}])
        page = self.local_index.search_build(built.build_id, "Preferred", limit=1, mode="lexical")

        self.assertEqual(built.counts.records, 65)
        # `json.dumps` tells 0 and False apart, which are equal in Python.
        self.assertEqual(
            json.dumps(page.hits[0].record.payload["raw"], sort_keys=True),
            json.dumps(raw, sort_keys=True),
        )
        self.assertEqual(built.texts, {"name": 65, "synonym": 1, "definition": 1})

    def test_every_page_requires_pinned_payload_release(self):
        for raw in (concept("C1", version="old"), concept("C1", version="")):
            with self.subTest(raw=raw), self.assertRaises(EVSReleaseMismatchError):
                self.build_pages([{"total": 1, "concepts": [raw]}])
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_offline_rebuild_and_activation_commands_need_no_upstream(self):
        with patch("nci_sip_mcp.http_client._open", side_effect=AssertionError("offline")):
            result = invoke(self.context, "index_rebuild", self.active.build_id)
            listed = invoke(self.context, "index_builds")
            self.assertEqual(len(listed["builds"]), 2)
            self.assertEqual(result["manifest"]["version"], "26.06e")
            self.assertNotEqual(result["buildId"], self.active.build_id)
            activated = invoke(self.context, "index_activate", result["buildId"])
        self.assertEqual(activated["buildId"], self.context.index.get_active_manifest().build_id)

    def test_full_build_operator_command_selects_release_once_and_does_not_activate(self):
        replies = [
            FakeResponse(json.dumps([terminology_row()]).encode()),
            FakeResponse(json.dumps({"total": 1, "concepts": [concept("C1")]}).encode()),
        ]
        with (
            patch("nci_sip_mcp.http_client._open", side_effect=replies) as opened,
            patch(
                PRODUCTION_SET,
                return_value=judged("C1", "C1"),
            ),
        ):
            result = invoke(self.context, "index_build")
        self.assertEqual(opened.call_count, 2)
        self.assertEqual(result["manifest"]["concepts"], 1)
        self.assertTrue(result["evaluation"]["passed"])
        self.assertEqual(result["evaluation"]["build_id"], result["buildId"])
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_the_build_report_counts_the_lists_that_came_as_null(self):
        page = {
            "total": 3,
            "concepts": [
                concept("C1", synonyms=None, definitions=None, properties=[]),
                concept("C2", synonyms=None),
                concept("C3"),
            ],
        }
        replies = [
            FakeResponse(json.dumps([terminology_row()]).encode()),
            FakeResponse(json.dumps(page).encode()),
        ]
        with (
            patch("nci_sip_mcp.http_client._open", side_effect=replies),
            patch(PRODUCTION_SET, return_value=judged("C1", "C1")),
        ):
            result = invoke(self.context, "index_build")
        self.assertEqual((result["manifest"]["concepts"], result["nullLists"]), (3, 3))

    def test_unmatched_full_build_calibration_names_candidate_and_blocks_activation(self):
        replies = [
            FakeResponse(json.dumps([terminology_row()]).encode()),
            FakeResponse(
                json.dumps({"total": 1, "concepts": [concept("C1", synonyms=None)]}).encode()
            ),
        ]
        with (
            patch("nci_sip_mcp.http_client._open", side_effect=replies),
            captured() as stream,
        ):
            result = invoke(self.context, "index_build")
        (warning,) = records(stream, "index_null_lists")
        self.assertEqual((warning["level"], warning["lists"]), ("WARNING", 1))
        candidate = next(b.manifest for b in self.local_index.list_builds() if not b.active)
        self.assertIn(candidate.build_id, result["error"]["message"])
        self.assertIn("was not measured for build", result["error"]["message"])
        with self.assertRaisesRegex(IndexEvaluationError, "not passed an evaluation"):
            self.local_index.activate(candidate.build_id)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_an_activation_names_the_finished_builds_that_it_deletes(self):
        waiting, chosen = (
            inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
            for _ in range(2)
        )
        self.local_index.evaluate(chosen.build_id, judged("C1", "Target"))
        activated = invoke(self.context, "index_activate", chosen.build_id)
        self.assertEqual(activated["deletedBuilds"], [waiting.build_id])
        self.assertEqual(build_ids(self.local_index), {chosen.build_id, self.active.build_id})
        again = invoke(self.context, "index_activate", chosen.build_id)
        self.assertEqual(again["deletedBuilds"], [])

    def assert_failed_evaluation(self, result, build_id):
        """An error, so that the command exits with 1; `index-builds` keeps the report."""
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertIn(f"Build {build_id} did not pass its evaluation", result["error"]["message"])
        self.assertIn("`index-builds`", result["error"]["message"])
        builds = invoke(self.context, "index_builds")["builds"]
        (report,) = [b["evaluation_report"] for b in builds if b["build_id"] == build_id]
        self.assertFalse(report["passed"])
        self.assertEqual(report["missing"]["records"], [{"source": "ncit", "key": "C2"}])

    def test_a_failed_evaluation_is_an_error_of_the_build_and_of_evaluate(self):
        replies = [
            FakeResponse(json.dumps([terminology_row()]).encode()),
            FakeResponse(json.dumps({"total": 1, "concepts": [concept("C1")]}).encode()),
        ]
        with (
            patch("nci_sip_mcp.http_client._open", side_effect=replies),
            patch(PRODUCTION_SET, return_value=judged("C2", "Missing")),
        ):
            built = invoke(self.context, "index_build")
            (candidate,) = build_ids(self.local_index) - {self.active.build_id}
            evaluated = invoke(self.context, "evaluate", build_id=candidate)
        for result in (built, evaluated):
            self.assert_failed_evaluation(result, candidate)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_a_sample_is_refused_while_a_finished_production_build_is_in_the_store(self):
        candidate = inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
        waiting = build_ids(self.local_index)
        self.context.evs = self.evs
        asked = list(self.evs.calls)
        result = invoke(self.context, "index_codes", ["C3262"])
        self.assertEqual(self.evs.calls, asked)  # refused before any request to EVS
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertIn(candidate.build_id, result["error"]["message"])
        self.assertIn("NCI_SIP_DATA_DIR", result["error"]["message"])
        self.assertEqual(build_ids(self.local_index), waiting)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)
        # The kept build can still be served, and a sample is refused after that too.
        self.local_index.evaluate(candidate.build_id, judged("C1", "Target"))
        self.local_index.activate(candidate.build_id)
        again = invoke(self.context, "index_codes", ["C3262"])
        self.assertIn("NCI_SIP_DATA_DIR", again["error"]["message"])

    def test_a_sample_is_refused_while_a_production_build_is_running(self):
        self.context.evs = self.evs
        embed, results = HashingEmbeddingProvider.embed, []

        def sample_meanwhile(provider, texts):
            if not results:
                results.append(None)  # the sample embeds too, if it is not refused
                results[0] = invoke(self.context, "index_codes", ["C3262"])
            return embed(provider, texts)

        with patch.object(HashingEmbeddingProvider, "embed", sample_meanwhile):
            built = inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
        self.assertIn(built.build_id, results[0]["error"]["message"])
        self.assertIn("still running; not listed by index-builds", results[0]["error"]["message"])
        self.assertIn("NCI_SIP_DATA_DIR", results[0]["error"]["message"])
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_a_sample_is_refused_when_a_production_build_finishes_during_its_download(self):
        self.context.evs = self.evs
        fetch, builds = self.evs.get_concepts_by_codes, []

        def build_meanwhile(codes, release):
            rows = [concept("C1", "Target")]
            builds.append(inactive_build(self.local_index, rows, kind="production"))
            return fetch(codes, release)

        with patch.object(self.evs, "get_concepts_by_codes", build_meanwhile):
            result = invoke(self.context, "index_codes", ["C3262"])
        self.assertIn(builds[0].build_id, result["error"]["message"])
        self.assertIn(builds[0].build_id, build_ids(self.local_index))

    def test_an_interrupted_production_build_does_not_block_samples(self):
        self.context.evs = self.evs
        # The clean-up after the interrupt fails too, as after a kill: the build stays in the store.
        locked = patch.object(SqliteStore, "replace_catalog", side_effect=IndexStorageError("x"))

        def interrupt(_provider, _texts):
            locked.start()
            self.addCleanup(locked.stop)
            raise KeyboardInterrupt

        with (
            patch.object(HashingEmbeddingProvider, "embed", interrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
        locked.stop()
        (left,) = [b for b in self.local_index.list_builds() if b.state == "building"]
        self.assertTrue(left.abandoned)
        self.assertNotIn("error", invoke(self.context, "index_codes", ["C3262"]))

    def test_production_rebuild_reports_fresh_failed_evaluation_and_cannot_activate(self):
        candidate = inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
        self.local_index.evaluate(candidate.build_id, judged("C1", "Target"))
        with patch(
            PRODUCTION_SET,
            return_value=judged("C2", "Missing"),
        ):
            result = invoke(self.context, "index_rebuild", candidate.build_id)
        (rebuilt,) = build_ids(self.local_index) - {self.active.build_id, candidate.build_id}
        self.assert_failed_evaluation(result, rebuilt)
        with self.assertRaisesRegex(IndexEvaluationError, "not passed an evaluation"):
            self.local_index.activate(rebuilt)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_evaluate_command_records_candidate_pass_without_activation(self):
        unavailable = invoke(self.context, "evaluate", build_id="missing")
        self.assertEqual(unavailable["error"]["code"], "internal_error")
        self.assertIn("Unknown build", unavailable["error"]["message"])
        candidate = inactive_build(self.local_index, [concept("C1", "Target")], kind="production")
        with patch(PRODUCTION_SET, return_value=judged("C1", "Target")):
            result = invoke(self.context, "evaluate", build_id=candidate.build_id)
        self.assertTrue(result["passed"])
        self.assertEqual(result["build_id"], candidate.build_id)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)
        self.local_index.activate(candidate.build_id)
        (active,) = [b for b in invoke(self.context, "index_builds")["builds"] if b["active"]]
        self.assertEqual(active["evaluation_report"], result)


class IndexOperatorResultTest(ServerFixture):
    def candidate(self):
        return inactive_build(self.local_index, [concept("C1", "One", active=True)])

    def test_activate_returns_selected_build_and_its_manifest(self):
        candidate = self.candidate()
        result = invoke(self.context, "index_activate", candidate.build_id)
        active = self.context.index.get_active_manifest()
        with correlated(result["manifest"]["provenance"]["correlationId"]):
            self.assertEqual(
                result,
                {
                    "buildId": candidate.build_id,
                    "manifest": active.to_result(),
                    "deletedBuilds": [],
                    "pendingRemoval": [],
                },
            )
        self.assertEqual(active.build_id, candidate.build_id)

    def test_sample_rebuild_has_exact_ungated_build_shape(self):
        candidate = self.candidate()
        result = invoke(self.context, "index_rebuild", candidate.build_id)
        (rebuilt,) = [
            item.manifest
            for item in self.local_index.list_builds()
            if item.manifest.build_id == result["buildId"]
        ]
        with correlated(result["manifest"]["provenance"]["correlationId"]):
            self.assertEqual(
                result,
                {"buildId": rebuilt.build_id, "manifest": manifest_record(rebuilt).to_result()},
            )


class SupersededBuildRemovalTest(ServerFixture):
    """Activation commits first; the builds it superseded are removed afterwards (#552)."""

    def setUp(self):
        super().setUp()
        self.active = self.candidate()
        self.local_index.activate(self.active.build_id)
        self.stale = sorted(self.candidate().build_id for _ in range(2))
        self.replacement = self.candidate()

    def candidate(self):
        return inactive_build(self.local_index, [concept("C1", "One", active=True)])

    def listed(self):
        return {item["build_id"] for item in invoke(self.context, "index_builds")["builds"]}

    def failing_removals(self):
        locked = IndexStorageError("database is locked", location="/private/path")
        return patch.object(SqliteStore, "remove", side_effect=locked)

    def test_a_failed_removal_is_reported_and_leaves_the_activation_and_the_rollback_target(self):
        with captured() as stream, self.failing_removals():
            result = invoke(self.context, "index_activate", self.replacement.build_id)

        active = self.context.index.get_active_manifest()
        self.assertEqual(active.build_id, self.replacement.build_id)
        self.assertEqual(result["buildId"], self.replacement.build_id)
        self.assertEqual(sorted(result["pendingRemoval"]), self.stale)
        self.assertEqual(result["deletedBuilds"], [])
        self.assertEqual(self.listed(), {self.active.build_id, self.replacement.build_id})
        (pending,) = records(stream, "index_build_removal_pending")
        self.assertEqual((pending["level"], sorted(pending["build_ids"])), ("WARNING", self.stale))
        self.assertNotIn("/private/path", stream.getvalue())

    def test_an_activation_is_reported_when_the_deleted_builds_cannot_be_read(self):
        activate = SemanticIndex.activate
        unreadable = patch.object(
            SemanticIndex,
            "list_builds",
            side_effect=IndexStorageError("disk I/O error", location="/private/path"),
        )

        def then_unreadable(index, build_id):
            activation = activate(index, build_id)
            unreadable.start()
            self.addCleanup(unreadable.stop)
            return activation

        with captured() as stream, patch.object(SemanticIndex, "activate", then_unreadable):
            result = invoke(self.context, "index_activate", self.replacement.build_id)

        self.assertEqual(result.get("buildId"), self.replacement.build_id, result)
        self.assertNotIn("deletedBuilds", result)
        self.assertEqual(result["pendingRemoval"], [])
        (warning,) = records(stream, "index_deleted_builds_unknown")
        self.assertEqual(
            (warning["level"], warning["build_id"]), ("WARNING", self.replacement.build_id)
        )
        self.assertNotIn("/private/path", stream.getvalue())

    def test_a_superseded_build_is_unknown_to_every_operator_command(self):
        with captured(), self.failing_removals():
            invoke(self.context, "index_activate", self.replacement.build_id)
        for operation in ("index_rebuild", "evaluate", "index_activate"):
            with self.subTest(operation=operation):
                error = invoke(self.context, operation, self.stale[0])["error"]
                self.assertEqual(
                    (error["code"], error["message"]),
                    (
                        "internal_error",
                        (
                            "Unknown build; list available builds with index-builds. Inspect "
                            "`index-builds` and retry against an available completed build."
                        ),
                    ),
                )

    def test_the_next_activation_removes_what_is_left_and_the_rollback_target_survives(self):
        with captured(), self.failing_removals():
            invoke(self.context, "index_activate", self.replacement.build_id)

        again = invoke(self.context, "index_activate", self.replacement.build_id)
        rollback = invoke(self.context, "index_activate", self.active.build_id)
        forward = invoke(self.context, "index_activate", self.replacement.build_id)

        self.assertEqual(again["pendingRemoval"], [])
        self.assertEqual(again["deletedBuilds"], self.stale)
        self.assertEqual(rollback["buildId"], self.active.build_id)
        self.assertEqual(forward["buildId"], self.replacement.build_id)
        self.assertEqual(self.listed(), {self.active.build_id, self.replacement.build_id})


class FullBuildInputValidationTest(ServerFixture):
    def setUp(self):
        super().setUp()
        self.context.evs = EVSClient("https://example.invalid", user_agent=product_user_agent())

    def test_downloaded_build_must_match_the_requested_release(self):
        with (
            patch.object(
                self.context.evs,
                "get_index_page",
                return_value=(1, [concept("C1", version="wrong")]),
            ),
            self.assertRaises(IndexCompatibilityError),
        ):
            full_build(self.context, release())
        self.assertFalse(self.local_index.store.path.exists())

    def test_full_build_refuses_a_concept_without_its_active_flag(self):
        row = {key: value for key, value in concept("C1").items() if key != "active"}
        with (
            patch.object(self.context.evs, "get_index_page", return_value=(1, [row])),
            self.assertRaisesRegex(EVSResponseError, "boolean active status"),
        ):
            full_build(self.context, release())
        self.assertFalse(self.local_index.store.path.exists())

    def test_full_build_rejects_null_nontext_and_whitespace_names(self):
        for name in (None, 7, " \t\n "):
            with (
                self.subTest(name=name),
                patch.object(
                    self.context.evs,
                    "get_index_page",
                    return_value=(
                        1,
                        [concept("C1", synonyms=[{"name": "Searchable alias"}]) | {"name": name}],
                    ),
                ),
                self.assertRaisesRegex(EVSResponseError, "preferred name"),
            ):
                full_build(self.context, release())
        self.assertFalse(self.local_index.store.path.exists())


class SampleRowValidationTest(ServerFixture):
    def test_a_sample_with_unusable_flags_is_refused_and_the_working_index_keeps_serving(self):
        # Semantic search pages fail as a whole on a stored concept without its boolean `active`.
        invoke(self.context, "index_codes", ["C3262"])
        working = self.context.index.get_active_manifest()
        usable = self.evs.concepts["C3262"]
        without_active = {key: value for key, value in usable.items() if key != "active"}
        query = {"query": "Neoplasm", "mode": "semantic"}
        for case, row in (
            ("no active", without_active),
            ("text active", usable | {"active": "true"}),
            ("text leaf", usable | {"leaf": "no"}),
        ):
            with self.subTest(case=case):
                self.evs.concepts["C3262"] = row

                refused = invoke(self.context, "index_codes", ["C3262"])
                is_error, searched = self.call("search_concepts", **query)

                code = refused.get("error", {}).get("code")
                self.assertEqual(code, "upstream_unavailable", refused)
                self.assertEqual(self.context.index.get_active_manifest(), working)
                self.assertFalse(is_error, searched)
                self.assertEqual(
                    [
                        (hit["concept"]["code"], hit["concept"]["active"])
                        for hit in searched["results"]
                    ],
                    [("C3262", True)],
                )
