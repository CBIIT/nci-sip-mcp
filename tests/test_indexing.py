import io
import json
import sqlite3
import sys
from contextlib import closing, redirect_stdout
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fakes import captured, concept, records, release, terminology_row
from nci_sip_mcp.cli import main
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.evs import EVSClient, EVSReleaseMismatchError, EVSResponseError
from nci_sip_mcp.index_adapter import manifest_record
from nci_sip_mcp.indexing import LocalIndex, evaluation, evaluation_sets, full_build
from nci_sip_mcp.invocation import IndexCompatibilityError, IndexEvaluationError, IndexStorageError
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.release import ReleaseContext
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evaluation_sets import sample_set_payload
from test_evs_client import FakeResponse
from test_index import normalized
from test_server import ServerFixture


def fixture_calibration(code, name):
    payload = sample_set_payload() | {
        "release": "26.06e",
        "queries": [{"query": name, "expected_codes": [code], "category": "name"}],
    }
    return evaluation_sets.parse_set(payload)


class FullBuildTest(ServerFixture):
    def setUp(self):
        super().setUp()
        invoke(self.context, "index_codes", ["C3262"])
        self.active = self.context.index.get_active_manifest()
        self.stored_active = self.local_index.get_active_manifest()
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
        self.assertEqual((built.concept_count, built.active), (1001, False))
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
                embedding_progress["batches"],
                embedding_progress["concepts"],
            ),
            (built.build_id, 16, 1001),
        )
        self.assertEqual(built.build_kind, "production")
        with self.assertRaisesRegex(IndexEvaluationError, "passing evaluation"):
            self.local_index.activate(built.build_id)
        evaluation.evaluate_build(
            self.local_index,
            self.context.embedding_provider,
            fixture_calibration("C1001", last["name"]),
            built.build_id,
        )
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
                self.assertEqual(self.local_index.list_builds(), [self.stored_active])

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
        self.assertEqual(self.local_index.list_builds(), [self.stored_active])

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
        with self.local_index._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM manifests").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0], 1)

    def test_full_build_preserves_raw_falsy_evidence_but_only_indexes_usable_text(self):
        ignored = (None, 0, False, [], {})
        evidence = {
            "synonyms": [{"name": "Alias"}, *({"name": value} for value in ignored)],
            "definitions": [{"definition": "Body"}, *({"definition": value} for value in ignored)],
        }
        raw = concept("C65", "Preferred") | evidence
        first = [concept(f"C{number}") for number in range(1, 65)]

        built, _ = self.build_pages([{"total": 65, "concepts": [*first, raw]}])
        hits, _ = self.local_index.search_build(
            built.build_id, "Preferred", self.context.embedding_provider, limit=1, mode="bm25"
        )

        self.assertEqual(built.concept_count, 65)
        self.assertEqual(
            json.dumps(hits[0].concept.raw, sort_keys=True), json.dumps(raw, sort_keys=True)
        )
        with self.local_index._connect() as conn:
            fields = conn.execute(
                "SELECT kind, text FROM fields WHERE build_id=? AND code=? ORDER BY position",
                (built.build_id, "C65"),
            )
            self.assertEqual(
                [tuple(field) for field in fields],
                [("name", "Preferred"), ("synonym", "Alias"), ("definition", "Body")],
            )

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
                "nci_sip_mcp.indexing.evaluation_sets.production_set",
                return_value=fixture_calibration("C1", "C1"),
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
            patch(
                "nci_sip_mcp.indexing.evaluation_sets.production_set",
                return_value=fixture_calibration("C1", "C1"),
            ),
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
        candidate = next(b for b in self.local_index.list_builds() if not b.active)
        self.assertIn(candidate.build_id, result["error"]["message"])
        self.assertIn("calibration does not match", result["error"]["message"])
        with self.assertRaisesRegex(IndexEvaluationError, "passing evaluation"):
            self.local_index.activate(candidate.build_id)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_production_rebuild_reports_fresh_failed_evaluation_and_cannot_activate(self):
        candidate = self.local_index.build(
            normalized([concept("C1", "Target")]),
            None,
            self.context.embedding_provider,
            build_kind="production",
        )
        evaluation.evaluate_build(
            self.local_index,
            self.context.embedding_provider,
            fixture_calibration("C1", "Target"),
            candidate.build_id,
        )
        with patch(
            "nci_sip_mcp.indexing.evaluation_sets.production_set",
            return_value=fixture_calibration("C2", "Missing"),
        ):
            result = invoke(self.context, "index_rebuild", candidate.build_id)
        self.assertFalse(result["evaluation"]["passed"])
        self.assertEqual(result["evaluation"]["gold_codes_not_indexed"], ["C2"])
        self.assertNotEqual(result["buildId"], candidate.build_id)
        with self.assertRaisesRegex(IndexEvaluationError, "passing evaluation"):
            self.local_index.activate(result["buildId"])
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_evaluate_command_records_candidate_pass_without_activation(self):
        unavailable = invoke(self.context, "evaluate", build_id="missing")
        self.assertEqual(unavailable["error"]["code"], "internal_error")
        self.assertIn("unavailable", unavailable["error"]["message"])
        candidate = self.local_index.build(
            normalized([concept("C1", "Target")]),
            None,
            self.context.embedding_provider,
            build_kind="production",
        )
        with patch(
            "nci_sip_mcp.indexing.evaluation_sets.production_set",
            return_value=fixture_calibration("C1", "Target"),
        ):
            result = invoke(self.context, "evaluate", build_id=candidate.build_id)
        self.assertTrue(result["passed"])
        self.assertEqual(result["build_id"], candidate.build_id)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)
        self.local_index.activate(candidate.build_id)
        self.assertEqual(self.local_index.get_active_manifest().evaluation_report, result)

    def test_evaluate_command_does_not_record_evidence_for_a_corrupt_candidate(self):
        candidate = self.local_index.build(
            normalized([concept("C1", "Target")]),
            None,
            self.context.embedding_provider,
            build_kind="production",
        )
        with self.local_index._connect() as conn:
            conn.execute(
                "UPDATE concepts SET payload=json_set(payload, '$.raw.version', NULL) "
                "WHERE build_id=?",
                (candidate.build_id,),
            )
        with patch(
            "nci_sip_mcp.indexing.evaluation_sets.production_set",
            return_value=fixture_calibration("C1", "Target"),
        ):
            result = invoke(self.context, "evaluate", build_id=candidate.build_id)

        self.assertIn("error", result)
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertCountEqual(self.local_index.list_builds(), [self.stored_active, candidate])


class IndexOperatorResultTest(ServerFixture):
    def candidate(self):
        return self.local_index.build(
            normalized([concept("C1", "One", active=True)]), None, self.context.embedding_provider
        )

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
                    "pendingRemoval": [],
                },
            )
        self.assertEqual(active.build_id, candidate.build_id)

    def test_sample_rebuild_has_exact_ungated_build_shape(self):
        candidate = self.candidate()
        result = invoke(self.context, "index_rebuild", candidate.build_id)
        rebuilt = next(
            item for item in self.local_index.list_builds() if item.build_id == result["buildId"]
        )
        with correlated(result["manifest"]["provenance"]["correlationId"]):
            self.assertEqual(
                result,
                {"buildId": rebuilt.build_id, "manifest": manifest_record(rebuilt).to_result()},
            )
        self.assertIsNone(rebuilt.evaluation_version)


class SupersededBuildRemovalTest(ServerFixture):
    """Activation commits first; the builds it superseded are removed afterwards (#552)."""

    def setUp(self):
        super().setUp()
        self.active = self.candidate()
        self.local_index.activate(self.active.build_id)
        self.stale = sorted(self.candidate().build_id for _ in range(2))
        self.replacement = self.candidate()

    def candidate(self):
        return self.local_index.build(
            normalized([concept("C1", "One", active=True)]), None, self.context.embedding_provider
        )

    def listed(self):
        return {item["build_id"] for item in invoke(self.context, "index_builds")["builds"]}

    def rows(self, build_id):
        with closing(sqlite3.connect(self.local_index.db_path)) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM manifests WHERE build_id = ?", (build_id,)
            ).fetchone()[0]

    def fail_removals_after(self, deleted):
        """After `deleted` successful removals, the next superseded build cannot be deleted."""

        connect = sqlite3.connect
        removed = []

        class RemovalConnection(sqlite3.Connection):
            def execute(self, statement, *parameters):
                if statement.startswith("DELETE FROM manifests"):
                    removed.append(parameters[0][0])
                    if len(removed) > deleted:
                        busy = sqlite3.OperationalError("database is locked")
                        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
                        raise busy
                return super().execute(statement, *parameters)

        return patch.object(
            sqlite3,
            "connect",
            lambda path, **options: connect(path, factory=RemovalConnection, **options),
        )

    def test_a_superseded_build_is_unknown_to_rebuild_and_evaluate(self):
        # No build can be removed, so the two builds the activation superseded stay in the file.
        with captured(), self.fail_removals_after(0):
            invoke(self.context, "index_activate", self.replacement.build_id)
        unknown = "Inspect `index-builds` and "
        for argv, message in (
            (
                ["index-rebuild", self.stale[0]],
                "Unknown build; list available builds with index-builds. "
                + unknown
                + "retry against an available completed build.",
            ),
            (
                ["evaluate", "--build-id", self.stale[0]],
                "Evaluation build is unavailable; list completed builds. "
                + unknown
                + "resolve the reported evaluation problem before retrying.",
            ),
        ):
            with self.subTest(argv[0]):
                stdout = io.StringIO()
                with (
                    patch("nci_sip_mcp.cli.configure_logging"),
                    patch("nci_sip_mcp.cli.Context", return_value=self.context),
                    patch.object(sys, "argv", ["nci-sip-mcp", *argv]),
                    redirect_stdout(stdout),
                ):
                    code = main()
                error = json.loads(stdout.getvalue()).get("error", {})
                self.assertEqual(
                    (code, error.get("code"), error.get("message")), (1, "internal_error", message)
                )
                self.assertEqual(self.rows(self.stale[0]), 1)  # present, but not offered

    def test_a_failed_removal_is_reported_and_leaves_the_activation_and_the_rollback_target(self):
        with captured() as stream, self.fail_removals_after(1):
            result = invoke(self.context, "index_activate", self.replacement.build_id)

        active = self.context.index.get_active_manifest()
        with correlated(result.get("manifest", {}).get("provenance", {}).get("correlationId")):
            self.assertEqual(
                result,
                {
                    "buildId": self.replacement.build_id,
                    "manifest": active.to_result(),
                    "pendingRemoval": [self.stale[1]],
                },
            )
        self.assertEqual(active.build_id, self.replacement.build_id)
        self.assertEqual(self.listed(), {self.active.build_id, self.replacement.build_id})
        self.assertEqual(self.rows(self.stale[0]), 0)
        pending = records(stream, "index_build_removal_pending")
        self.assertEqual(
            [(item["level"], item["build_ids"]) for item in pending],
            [("WARNING", [self.stale[1]])],
        )

    def test_removal_stops_at_the_first_storage_failure_and_names_every_build_left(self):
        with captured() as stream, self.fail_removals_after(0):
            result = invoke(self.context, "index_activate", self.replacement.build_id)

        self.assertEqual(result["pendingRemoval"], self.stale)
        self.assertEqual([self.rows(build_id) for build_id in self.stale], [1, 1])
        self.assertEqual(
            [item["build_ids"] for item in records(stream, "index_build_removal_pending")],
            [self.stale],
        )

    def test_a_held_writer_defers_cleanup_without_undoing_activation(self):
        with closing(sqlite3.connect(self.local_index.db_path, timeout=0)) as writer:

            def hold_write_lock(event, _details):
                if event == "index_activated":
                    writer.execute("BEGIN IMMEDIATE")

            index = LocalIndex(self.local_index.data_dir, on_event=hold_write_lock)
            active, pending = index.activate_and_report(self.replacement.build_id)
            self.assertTrue(writer.in_transaction)

        self.assertEqual(active.build_id, self.replacement.build_id)
        self.assertEqual(index.get_active_manifest().build_id, self.replacement.build_id)
        self.assertEqual(pending, self.stale)
        self.assertEqual([self.rows(build_id) for build_id in pending], [1, 1])
        self.assertEqual(index.activate_and_report(self.replacement.build_id)[1], [])
        self.assertEqual([self.rows(build_id) for build_id in pending], [0, 0])

    def failing_activation_commit(self):
        """Make the commit of an activation fail: a deferred constraint broken by the switch."""

        with closing(sqlite3.connect(self.local_index.db_path)) as conn, conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS parent (id INTEGER PRIMARY KEY);"
                "CREATE TABLE IF NOT EXISTS child (parent_id INTEGER REFERENCES parent(id) "
                "DEFERRABLE INITIALLY DEFERRED);"
                "CREATE TRIGGER IF NOT EXISTS break_on_switch AFTER UPDATE OF active ON manifests "
                "WHEN NEW.active = 1 BEGIN INSERT INTO child VALUES (999); END;"
            )
        connect = sqlite3.connect

        class Enforcing(sqlite3.Connection):
            def __init__(self, *arguments, **options):
                super().__init__(*arguments, **options)
                self.execute("PRAGMA foreign_keys = ON")

        return patch.object(
            sqlite3,
            "connect",
            lambda path, **options: connect(path, factory=Enforcing, **options),
        )

    def test_a_failed_activation_commit_announces_nothing_and_keeps_the_old_build(self):
        provider = self.context.embedding_provider
        operations = {
            "index-activate": lambda index: index.activate(self.replacement.build_id),
            "sample": lambda index: index.upsert_concepts(
                normalized([concept("C2", "Two")]), None, provider
            ),
        }
        for label, operation in operations.items():
            with self.subTest(label):
                events = []
                index = LocalIndex(
                    self.local_index.data_dir,
                    on_event=lambda name, _d, sink=events: sink.append(name),
                )
                with self.failing_activation_commit(), self.assertRaises(sqlite3.IntegrityError):
                    operation(index)
                self.assertEqual([name for name in events if name == "index_activated"], [])
                self.assertEqual(index.get_active_manifest().build_id, self.active.build_id)

    def listing_fault(self, *, fail_after):
        """Make the listing of superseded builds fail once `fail_after` listings have run.

        Returns the patch and the list of listings seen, so a test can prove the fault matched.
        """

        connect = sqlite3.connect
        listings = []

        class Listing(sqlite3.Connection):
            def execute(self, statement, *parameters):
                if "'superseded'" in statement and statement.lstrip().upper().startswith("SELECT"):
                    listings.append(statement)
                    if len(listings) > fail_after:
                        full = sqlite3.OperationalError("database or disk is full")
                        full.sqlite_errorcode = sqlite3.SQLITE_FULL
                        raise full
                return super().execute(statement, *parameters)

        return (
            patch.object(
                sqlite3,
                "connect",
                lambda path, **options: connect(path, factory=Listing, **options),
            ),
            listings,
        )

    def test_activating_the_already_active_build_announces_nothing(self):
        """A no-op activation is not a switch: no `index_activated` record, nothing switched."""

        events = []
        index = LocalIndex(
            self.local_index.data_dir, on_event=lambda name, _d, sink=events: sink.append(name)
        )
        activation = index.activate_and_report(self.active.build_id)

        self.assertEqual([name for name in events if name == "index_activated"], [])
        self.assertEqual(index.get_active_manifest().build_id, self.active.build_id)
        self.assertEqual(activation[0].build_id, self.active.build_id)

    def test_the_superseded_listing_is_read_inside_the_activation_transaction(self):
        """If the first listing fails the activation fails: it cannot be a read after the commit."""

        events = []
        index = LocalIndex(
            self.local_index.data_dir, on_event=lambda name, _d, sink=events: sink.append(name)
        )
        fault, listings = self.listing_fault(fail_after=0)
        with fault, self.assertRaises(IndexStorageError):
            index.activate_and_report(self.replacement.build_id)

        self.assertEqual(len(listings), 1)
        self.assertEqual(index.get_active_manifest().build_id, self.active.build_id)
        self.assertEqual([name for name in events if name == "index_activated"], [])

    def test_the_activation_result_needs_no_read_after_the_commit(self):
        """One listing, inside the transaction; a later listing would fail and must not be made."""

        fault, listings = self.listing_fault(fail_after=1)
        with fault:
            result = invoke(self.context, "index_activate", self.replacement.build_id)

        self.assertEqual(len(listings), 1)
        self.assertEqual(result.get("buildId"), self.replacement.build_id)
        self.assertEqual(result.get("pendingRemoval"), [])
        self.assertEqual([self.rows(build_id) for build_id in self.stale], [0, 0])

    def test_the_next_activation_removes_what_is_left_and_the_rollback_target_survives(self):
        with self.fail_removals_after(1):
            invoke(self.context, "index_activate", self.replacement.build_id)

        hidden = invoke(self.context, "index_activate", self.stale[1])
        again = invoke(self.context, "index_activate", self.replacement.build_id)
        rollback = invoke(self.context, "index_activate", self.active.build_id)
        forward = invoke(self.context, "index_activate", self.replacement.build_id)

        self.assertEqual(hidden.get("error", {}).get("code"), "internal_error")
        self.assertEqual(again.get("pendingRemoval"), [])
        self.assertEqual(self.rows(self.stale[1]), 0)
        self.assertEqual(rollback.get("buildId"), self.active.build_id)
        self.assertEqual(forward.get("buildId"), self.replacement.build_id)
        self.assertEqual(self.listed(), {self.active.build_id, self.replacement.build_id})

    def test_a_delete_trigger_refusal_rolls_back_cleanup_but_not_activation(self):
        with closing(sqlite3.connect(self.local_index.db_path)) as conn, conn:
            conn.execute(
                "CREATE TRIGGER refuse_delete BEFORE DELETE ON manifests "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )

        with self.assertRaises(sqlite3.IntegrityError):
            invoke(self.context, "index_activate", self.replacement.build_id)

        self.assertEqual(
            self.context.index.get_active_manifest().build_id, self.replacement.build_id
        )
        self.assertEqual(self.listed(), {self.active.build_id, self.replacement.build_id})
        self.assertEqual([self.rows(build_id) for build_id in self.stale], [1, 1])
        with closing(sqlite3.connect(self.local_index.db_path)) as conn:
            rows = conn.execute(
                "SELECT build_id, code FROM concepts WHERE build_id IN (?, ?) ORDER BY build_id",
                self.stale,
            ).fetchall()
        self.assertEqual(rows, [(build_id, "C1") for build_id in self.stale])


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
        self.assertEqual(self.local_index.list_builds(), [])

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
        self.assertEqual(self.local_index.list_builds(), [])
