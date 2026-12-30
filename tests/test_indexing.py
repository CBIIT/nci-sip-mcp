import io
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from index_cases import build_ids, inactive_build, judged

from fakes import captured, concept, records
from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.errors import correlated
from nci_sip_mcp.evs import EVSClient
from nci_sip_mcp.index_adapter import SqliteStore, manifest_record
from nci_sip_mcp.indexing import SemanticIndex
from nci_sip_mcp.invocation import IndexEvaluationError, IndexStorageError
from nci_sip_mcp.registry import invoke
from nci_sip_mcp.release import ReleaseContext
from nci_sip_mcp.traffic_identity import product_user_agent
from test_evs_client import FakeResponse
from test_server import ServerFixture

PRODUCTION_SET = "nci_sip_mcp.indexing.production_set"
EXCERPT = Path(__file__).with_name("fixtures") / "ncit-26.09d-excerpt.owl"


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

    def test_offline_rebuild_and_activation_commands_need_no_upstream(self):
        with patch("nci_sip_mcp.http_client._open", side_effect=AssertionError("offline")):
            result = invoke(self.context, "index_rebuild", self.active.build_id)
            listed = invoke(self.context, "index_builds")
            self.assertEqual(len(listed["builds"]), 2)
            self.assertEqual(result["manifest"]["version"], "26.06e")
            self.assertNotEqual(result["buildId"], self.active.build_id)
            activated = invoke(self.context, "index_activate", result["buildId"])
        self.assertEqual(activated["buildId"], self.context.index.get_active_manifest().build_id)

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

    def build_from(self, members, release="26.09d"):
        archive = io.BytesIO()
        with ZipFile(archive, "w") as written:
            for member, content in members.items():
                written.writestr(member, content, compress_type=ZIP_DEFLATED)
        self.context.settings = replace(self.settings, evs_ftp_url="https://ftp.invalid/ncit")
        reply = FakeResponse(archive.getvalue(), {"Content-Type": "application/zip"})
        with patch("nci_sip_mcp.http_client._open", return_value=reply):
            return invoke(self.context, "index_build", release=release)

    def test_an_unusable_archive_is_refused_before_any_build(self):
        owl = EXCERPT.read_bytes()
        prolog, _, body = owl.partition(b"<rdf:RDF")
        bomb = b'<!DOCTYPE rdf:RDF [<!ENTITY a "aaaa">]>'
        cases = (
            ("document type", {"Thesaurus.owl": prolog + bomb + b"<rdf:RDF" + body}, "upstream"),
            ("other member", {"Other.owl": owl}, "not_found"),
            ("extra member", {"Thesaurus.owl": owl, "Other.owl": owl}, "not_found"),
            ("truncated member", {"Thesaurus.owl": owl[: len(owl) // 2]}, "upstream"),
        )
        for name, members, code in cases:
            with self.subTest(name):
                result = self.build_from(members)
                self.assertTrue(result["error"]["code"].startswith(code), result)
                self.assertEqual(build_ids(self.local_index), self.stored)
        self.assertEqual(self.context.index.get_active_manifest(), self.active)

    def test_a_failed_evaluation_is_an_error_of_the_build_and_of_evaluate(self):
        with patch(PRODUCTION_SET, return_value=judged("C2", "Missing", release="26.09d")):
            built = self.build_from({"Thesaurus.owl": EXCERPT.read_bytes()})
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
