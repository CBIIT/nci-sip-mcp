"""Snapshot lifecycle and field attribution are caller-visible index guarantees."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import numpy as np
from index_cases import RAW_CONCEPTS, PackageIndexCase
from index_cases import index_payload as concept
from index_cases import stored_rows as normalized

from nci_sip_mcp.context import HashingEmbeddingProvider
from nci_sip_mcp.index_adapter import PageQuery, SearchPin
from nci_sip_mcp.indexing import LocalIndex
from nci_sip_mcp.invocation import (
    IndexCompatibilityError,
    IndexCursorError,
    IndexEvaluationError,
    IndexStateError,
    IndexStorageError,
)


@contextmanager
def before_reading_concept_payloads(reader, transition):
    """Interleave a writer at the SQLite boundary without replacing either read."""
    connect = LocalIndex._connect
    transitions = []

    def authorize(action, table, column, _database, _trigger):
        if (action, table, column) == (
            sqlite3.SQLITE_READ,
            "concepts",
            "payload",
        ) and not transitions:
            transitions.append(transition())
        return sqlite3.SQLITE_OK

    @contextmanager
    def observed(index):
        with connect(index) as conn:
            if index is reader:
                conn.set_authorizer(authorize)
            yield conn

    with patch.object(LocalIndex, "_connect", observed):
        yield transitions


class BuildLifecycleTest(PackageIndexCase):
    def test_candidate_search_does_not_change_active_build_or_rollback_target(self):
        index = self.build()
        active = index.get_active_manifest()
        candidate = index.build(
            normalized([dict(RAW_CONCEPTS[0], code="C999")]), None, self.provider
        )
        before = index.list_builds()
        hits, manifest = index.search_build(candidate.build_id, "neoplasm", self.provider)
        self.assertEqual([hit.concept.code for hit in hits], ["C999"])
        self.assertEqual(manifest.build_id, candidate.build_id)
        self.assertFalse(manifest.active)
        self.assertEqual(index.get_active_manifest(), active)
        self.assertEqual(index.list_builds(), before)

    def test_candidate_search_snapshot_survives_concurrent_candidate_removal(self):
        index = self.build()
        candidate = index.build(
            normalized([dict(RAW_CONCEPTS[0], code="C999")]), None, self.provider
        )
        other = index.build(normalized([dict(RAW_CONCEPTS[0], code="C888")]), None, self.provider)
        embed = self.provider.embed

        def activate_during_query(texts):
            index.activate(other.build_id)
            return embed(texts)

        with patch.object(self.provider, "embed", side_effect=activate_during_query):
            hits, manifest = index.search_build(candidate.build_id, "neoplasm", self.provider)
        self.assertEqual([hit.concept.code for hit in hits], ["C999"])
        self.assertEqual(manifest.build_id, candidate.build_id)
        self.assertEqual(index.get_active_manifest().build_id, other.build_id)
        with self.assertRaisesRegex(IndexEvaluationError, "unavailable"):
            index.search_build(candidate.build_id, "neoplasm", self.provider)

    def test_a_sample_whose_activation_check_fails_leaves_no_inactive_snapshot(self):
        index = self.build()
        active = index.get_active_manifest()
        other = index.build(normalized([dict(RAW_CONCEPTS[0], code="C888")]), None, self.provider)
        embed = self.provider.embed

        def activate_during_sample(texts):
            self.assertCountEqual(index.list_builds(), [active, other])
            with index._connect() as conn:
                (staged,) = conn.execute(
                    "SELECT build_id FROM manifests WHERE state = 'building'"
                ).fetchone()
            with self.assertRaisesRegex(IndexStateError, "Unknown completed build"):
                index.activate(staged)
            index.activate(other.build_id)
            return embed(texts)

        with (
            patch.object(self.provider, "embed", side_effect=activate_during_sample),
            self.assertRaisesRegex(IndexStateError, "changed during sample indexing"),
        ):
            index.upsert_concepts(
                normalized([dict(RAW_CONCEPTS[0], code="C777")]), None, self.provider
            )

        self.assertEqual(
            {build.build_id for build in index.list_builds()}, {active.build_id, other.build_id}
        )
        self.assertEqual(index.get_active_manifest().build_id, other.build_id)
        with index._connect() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM manifests WHERE state = 'building'").fetchone()[
                    0
                ],
                0,
            )

    def test_candidate_search_requires_completed_compatible_build_without_active_index(self):
        index = LocalIndex(self.path)
        candidate = index.build(normalized(RAW_CONCEPTS), None, self.provider)
        hits, manifest = index.search_build(candidate.build_id, "neoplasm", self.provider)
        self.assertTrue(hits)
        self.assertEqual(manifest.build_id, candidate.build_id)
        self.assertIsNone(index.get_active_manifest())
        with self.assertRaises(IndexCompatibilityError):
            index.search_build(candidate.build_id, "neoplasm", HashingEmbeddingProvider(64))
        with index._connect() as conn:
            conn.execute("UPDATE manifests SET state = 'building'")
        with self.assertRaisesRegex(IndexEvaluationError, "unavailable"):
            index.search_build(candidate.build_id, "neoplasm", self.provider)

    def test_cursor_expires_before_checking_a_replacement_builds_provider(self):
        index = self.build()
        active = index.get_active_manifest()
        replacement = index.build(
            normalized([dict(RAW_CONCEPTS[0], version="replacement")]),
            None,
            HashingEmbeddingProvider(dimensions=64),
        )
        index.activate(replacement.build_id)
        with self.assertRaises(IndexCursorError) as raised:
            index.search_page(
                PageQuery("cancer", 10, "hybrid"),
                self.provider,
                pin=SearchPin(release=active.release_version, build_id=active.build_id),
            )
        self.assertEqual(raised.exception.details["cursorRelease"], active.release_version)
        self.assertEqual(raised.exception.details["currentRelease"], replacement.release_version)

    def test_unusable_build_lease_reports_storage_error_and_keeps_active_index(self):
        index = self.build()
        active = index.get_active_manifest()
        connect = sqlite3.connect

        def block_new_lease(path, **options):
            if Path(path).name.startswith("build-"):
                Path(path).mkdir()
            return connect(path, **options)

        with (
            patch.object(sqlite3, "connect", side_effect=block_new_lease),
            self.assertRaises(IndexStorageError) as raised,
        ):
            index.build(normalized(RAW_CONCEPTS), None, self.provider)
        (lease_path,) = self.path.glob("build-*.sqlite3")
        self.assertEqual(raised.exception.index_file, lease_path)
        self.assertEqual(index.list_builds(), [active])
        self.assertEqual(index.get_active_manifest(), active)

    def test_another_cache_writer_succeeds_mid_build_and_cannot_activate_partial_data(self):
        index = self.build()
        embed = self.provider.embed
        calls = []
        second_batch = 2

        def write_during_second_batch(texts):
            calls.append(len(texts))
            if len(calls) == second_batch:
                with index._connect() as conn:
                    building = conn.execute(
                        "SELECT build_id FROM manifests WHERE state = 'building'"
                    ).fetchone()[0]
                    count = conn.execute(
                        "SELECT COUNT(*) FROM concepts WHERE build_id = ?", (building,)
                    ).fetchone()[0]
                self.assertEqual(count, 64)
                with self.assertRaisesRegex(IndexStateError, "Unknown completed build"):
                    index.activate(building)
                index.upsert_concepts(
                    normalized([dict(RAW_CONCEPTS[0], code="C999")]),
                    None,
                    HashingEmbeddingProvider(),
                )
            return embed(texts)

        rows = [dict(RAW_CONCEPTS[0], code=f"C{number}") for number in range(65)]
        with patch.object(self.provider, "embed", side_effect=write_during_second_batch):
            built = index.build(normalized(rows), None, self.provider)
        self.assertEqual(built.concept_count, 65)
        self.assertIsNotNone(index.get_concept_snapshot("C999")[1])
        self.assertFalse(built.active)
        self.assertEqual(list(self.path.glob("build-*.sqlite3")), [])

    def test_cache_payload_and_manifest_share_snapshot_during_activation(self):
        index = self.build()
        active = index.get_active_manifest()
        other = index.build(
            normalized([dict(RAW_CONCEPTS[1], version="other")]), None, self.provider
        )
        reader = LocalIndex(self.path)
        with before_reading_concept_payloads(
            reader, lambda: index.activate(other.build_id)
        ) as moves:
            manifest, cached = reader.get_concept_snapshot("C3262")
        self.assertEqual([move.build_id for move in moves], [other.build_id])
        self.assertEqual(manifest, active)
        self.assertEqual(cached.release_version, active.release_version)
        self.assertEqual(index.get_active_manifest().release_version, "other")

    def test_activation_is_idempotent_and_unknown_rebuild_preserves_the_active_build(self):
        index = self.build()
        active = index.get_active_manifest()
        self.assertEqual(index.activate(active.build_id), active)
        with self.assertRaisesRegex(IndexStateError, "Unknown build"):
            index.rebuild("unknown", self.provider)
        self.assertEqual(index.get_active_manifest(), active)

    def test_failed_activation_rolls_back_the_active_flag_and_retention(self):
        index = self.build()
        active = index.get_active_manifest()
        built = index.build(normalized([RAW_CONCEPTS[0]]), None, self.provider)
        with index._connect() as conn:
            conn.execute(
                "CREATE TRIGGER refuse_activation BEFORE UPDATE ON manifests "
                "WHEN NEW.active = 1 BEGIN SELECT RAISE(ABORT, 'blocked'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            index.activate(built.build_id)
        self.assertEqual(index.get_active_manifest(), active)
        self.assertEqual(len(index.list_builds()), 2)

    def test_interrupted_build_stays_hidden_until_next_start_removes_it(self):
        index = self.build()
        active = index.get_active_manifest()
        embed = self.provider.embed
        calls = []
        second_batch = 2

        def interrupt_second_batch(texts):
            calls.append(len(texts))
            if len(calls) == second_batch:
                raise KeyboardInterrupt
            return embed(texts)

        rows = [dict(RAW_CONCEPTS[0], code=f"C{number}") for number in range(65)]
        with (
            patch.object(self.provider, "embed", side_effect=interrupt_second_batch),
            self.assertRaises(KeyboardInterrupt),
        ):
            index.build(normalized(rows), None, self.provider)
        self.assertEqual(index.list_builds(), [active])
        self.assertEqual(self.provider.embed, embed)
        with index._connect() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM manifests WHERE state = 'building'").fetchone()[
                    0
                ],
                1,
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0], 66)
        next_build = index.build(normalized(RAW_CONCEPTS), None, self.provider)
        self.assertEqual(next_build.concept_count, 2)
        with index._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0], 4)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM manifests WHERE state = 'building'").fetchone()[
                    0
                ],
                0,
            )

    def test_invalid_streams_never_leave_partial_snapshots(self):
        index = self.build()
        active = index.get_active_manifest()
        cases = [
            ([], "No concepts were provided"),
            ([RAW_CONCEPTS[0], dict(RAW_CONCEPTS[1], version="other")], "mix concept release"),
            ([dict(RAW_CONCEPTS[0], code="")], "missing or duplicate concept code"),
            ([RAW_CONCEPTS[0], RAW_CONCEPTS[0]], "missing or duplicate concept code"),
            ([dict(RAW_CONCEPTS[0], name="", definitions=[], synonyms=[])], "no indexable text"),
        ]
        for rows, reason in cases:
            with self.subTest(rows=rows), self.assertRaisesRegex(RuntimeError, reason):
                index.build(normalized(iter(rows)), None, self.provider)
        with self.assertRaises(IndexCompatibilityError):
            index.build(
                normalized(RAW_CONCEPTS), None, self.provider, expected_release_version="other"
            )
        self.assertEqual(index.list_builds(), [active])
        self.assertEqual(index.get_active_manifest(), active)
        self.assertEqual(index.get_concept_snapshot("C3262")[1].preferred_name, "Neoplasm")

    def test_embedding_dimension_change_between_batches_rolls_back(self):
        index = self.build()
        embed = self.provider.embed
        calls = []

        def changing(texts):
            calls.append(len(texts))
            vectors = embed(texts)
            return vectors if len(calls) == 1 else [row[:2] for row in vectors]

        rows = [dict(RAW_CONCEPTS[0], code=f"C{number}") for number in range(65)]
        with (
            patch.object(self.provider, "embed", side_effect=changing),
            self.assertRaisesRegex(IndexCompatibilityError, "changed during"),
        ):
            index.build(normalized(rows), None, self.provider)
        self.assertEqual(index.get_active_manifest().concept_count, 2)
        self.assertEqual(len(index.list_builds()), 1)

    def test_inactive_build_cannot_change_active_bm25_statistics(self):
        index = self.build()
        before = index.search("kinase tumor", self.provider, mode="bm25")
        index.build(
            normalized([dict(RAW_CONCEPTS[0], code=f"C{n}") for n in range(50)]),
            None,
            self.provider,
        )
        self.assertEqual(index.search("kinase tumor", self.provider, mode="bm25"), before)

    def test_inactive_same_release_build_does_not_change_readers_and_can_roll_back(self):
        index = self.build()
        old = index.get_active_manifest()
        changed = dict(RAW_CONCEPTS[1], name="Changed Name")

        built = index.build(normalized([changed]), None, self.provider)

        self.assertFalse(built.active)
        self.assertEqual(index.get_active_manifest(), old)
        self.assertEqual(index.get_concept_snapshot("C3262")[1].preferred_name, "Neoplasm")
        index.activate(built.build_id)
        self.assertEqual(index.get_concept_snapshot("C3262")[1].preferred_name, "Changed Name")
        index.activate(old.build_id)
        self.assertEqual(index.get_concept_snapshot("C3262")[1].preferred_name, "Neoplasm")

    def test_third_activation_keeps_only_active_and_previous_build(self):
        index = self.build()
        first = index.get_active_manifest()
        second = index.build(normalized([RAW_CONCEPTS[0]]), None, self.provider)
        index.activate(second.build_id)
        third = index.build(normalized([RAW_CONCEPTS[1]]), None, self.provider)
        index.activate(third.build_id)

        self.assertEqual(
            {item.build_id for item in index.list_builds()}, {second.build_id, third.build_id}
        )
        with self.assertRaisesRegex(IndexStateError, "Unknown completed build"):
            index.activate(first.build_id)
        index.activate(second.build_id)
        self.assertEqual(
            index.get_concept_snapshot("C40704")[1].preferred_name, RAW_CONCEPTS[0]["name"]
        )


class FieldSearchTest(PackageIndexCase):
    def test_name_wins_field_ties_and_exact_name_beats_an_adversarial_model(self):
        provider = HashingEmbeddingProvider(dimensions=2)
        rows = [
            concept(
                code,
                f"{label} preferred name",
                synonyms=[{"name": f"{label} alias"}],
                definitions=[{"definition": f"{label} definition"}],
            )
            for code, label in (("C9", "Exact"), ("C1", "Other"))
        ]
        vectors = {"Exact": [1.0, 0.0], "Other": [0.0, 1.0], "arbitrary": [1.0, 1.0]}
        with patch.object(
            provider,
            "embed",
            side_effect=lambda texts: [vectors[text.split()[0]] for text in texts],
        ):
            index = self.build(rows, provider=provider)
            tied = index.search("arbitrary query", provider, mode="vector")
        with self.subTest(rule="field tie"):
            self.assertEqual([hit.matched_on for hit in tied], ["name", "name"])
        # The exact-name query points to the other concept in vector space.
        with (
            self.subTest(rule="exact name"),
            patch.object(provider, "embed", return_value=[vectors["Other"]]),
        ):
            hits = index.search("Exact preferred name", provider, limit=1, mode="vector")
            self.assertEqual(
                [(hit.concept.code, hit.score, hit.matched_on) for hit in hits],
                [("C9", 1.0, "name")],
            )

    def test_distinct_field_text_is_embedded_once_and_search_reports_its_kind(self):
        calls = []
        embed = self.provider.embed

        def record(texts):
            calls.extend(texts)
            return embed(texts)

        raw = dict(
            RAW_CONCEPTS[1],
            name="Neoplasm concept",
            synonyms=[{"name": "Neoplasm concept"}, {"name": "Tumor"}],
            definitions=[
                {"definition": "Neoplasm concept"},
                {"definition": "Tumor"},
                {"definition": "A benign or malignant tissue growth."},
            ],
        )
        index = LocalIndex(self.path)
        with patch.object(self.provider, "embed", side_effect=record):
            index.upsert_concepts(normalized([raw]), None, self.provider)

        # A partial query avoids exact-name promotion and matches only the intended field text.
        for query, kind in (
            ("Neoplasm", "name"),
            ("Tumor", "synonym"),
            ("benign malignant tissue", "definition"),
        ):
            with self.subTest(query=query):
                hit = index.search(query, self.provider, mode="bm25")[0]
                self.assertEqual(hit.concept.code, "C3262")
                self.assertEqual(hit.matched_on, kind)
        self.assertEqual(
            calls, ["Neoplasm concept", "Tumor", "A benign or malignant tissue growth."]
        )

    def test_exact_name_normalizes_case_nfc_and_whitespace(self):
        raw = dict(RAW_CONCEPTS[1], code="C9", name="Café   Cell", synonyms=[], definitions=[])
        index = self.build([raw, dict(RAW_CONCEPTS[0], code="C1")])

        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                hits = index.search("  CAFE\u0301\tCELL ", self.provider, limit=1, mode=mode)
                self.assertEqual(hits[0].concept.code, "C9")
                self.assertEqual(hits[0].matched_on, "name")


class BuildStorageIntegrityTest(PackageIndexCase):
    def test_expired_cursor_names_requested_and_current_releases(self):
        index = self.build([concept("C1")])
        old = index.get_active_manifest()
        index.upsert_concepts(normalized([concept("C2", version="new")]), None, self.provider)
        with self.assertRaises(IndexCursorError) as raised:
            index.search_page(
                PageQuery("term", 10, "hybrid"),
                self.provider,
                pin=SearchPin(release="old", build_id=old.build_id),
            )
        self.assertEqual(
            raised.exception.details, {"cursorRelease": "old", "currentRelease": "new"}
        )

    def test_evaluation_inputs_survive_concurrent_candidate_pruning(self):
        index = self.build([concept("C1")])
        candidate = index.build(normalized([concept("C2")]), None, self.provider)
        replacement = index.build(normalized([concept("C3")]), None, self.provider)
        reader = LocalIndex(self.path)
        with before_reading_concept_payloads(
            reader, lambda: index.activate(replacement.build_id)
        ) as moves:
            manifest, missing = reader.evaluation_inputs(candidate.build_id, {"C2"})
        self.assertEqual([move.build_id for move in moves], [replacement.build_id])
        self.assertEqual((manifest.build_id, missing), (candidate.build_id, []))
        self.assertNotIn(candidate.build_id, {item.build_id for item in index.list_builds()})

    def test_pruning_removes_vectors_and_fts_storage(self):
        index = self.build([concept("C1")])
        old = index.get_active_manifest().build_id
        index.upsert_concepts(normalized([concept("C2")]), None, self.provider)
        index.upsert_concepts(normalized([concept("C3")]), None, self.provider)
        with index._connect() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM concept_vectors WHERE build_id = ?", (old,)
                ).fetchone()[0],
                0,
            )
            self.assertIsNone(
                conn.execute(
                    "SELECT name FROM sqlite_master WHERE name = ?", (f"fts_{old}",)
                ).fetchone()
            )

    def test_stale_cleanup_reports_sqlite_io_error_and_rolls_back(self):
        index = self.build([concept("C1")])
        active = index.get_active_manifest()
        stale = index.build(normalized([concept("C2")]), None, self.provider)
        with index._connect() as conn:
            conn.execute(
                "UPDATE manifests SET state = 'building' WHERE build_id = ?", (stale.build_id,)
            )
            snapshot = list(conn.iterdump())
        connect = sqlite3.connect

        class FailStaleDelete(sqlite3.Connection):
            def execute(self, sql, parameters=(), /):
                if sql.startswith("DELETE FROM concepts") and parameters == (stale.build_id,):
                    error = sqlite3.OperationalError("index I/O failure")
                    error.sqlite_errorcode = sqlite3.SQLITE_IOERR
                    raise error
                return super().execute(sql, parameters)

        with (
            patch.object(
                sqlite3,
                "connect",
                side_effect=lambda path, **options: connect(
                    path, factory=FailStaleDelete, **options
                ),
            ),
            self.assertRaisesRegex(IndexStorageError, "index I/O failure") as raised,
        ):
            index.build(normalized([concept("C3")]), None, self.provider)
        self.assertEqual(raised.exception.index_file, index.db_path)
        self.assertEqual(index.get_active_manifest(), active)
        with index._connect() as conn:
            self.assertEqual(list(conn.iterdump()), snapshot)


class RankingBoundaryTest(PackageIndexCase):
    def test_scoring_batches_bound_field_work_without_dropping_the_remainder(self):
        query = "kinase"
        sample = concept(
            "C1",
            "kinase primary",
            synonyms=[{"name": f"kinase alias{i}"} for i in range(2047)],
            definitions=[{"definition": query}],
        )
        provider = HashingEmbeddingProvider(dimensions=2)
        bm25_sizes: list[int] = []
        vector_groups: list[int] = []
        vector_sizes: list[int] = []
        connect, norm = sqlite3.connect, np.linalg.norm

        class ObservedCursor(sqlite3.Cursor):
            def fetchmany(self, size=1):
                rows = super().fetchmany(size)
                if not rows:
                    return rows
                columns = tuple(column[0] for column in self.description)
                if columns == ("code", "kind", "bm25"):
                    bm25_sizes.append(len(rows))
                elif columns == ("code", "kinds", "vector"):
                    vector_groups.append(sum(len(row["kinds"]) for row in rows))
                return rows

        class ObservedConnection(sqlite3.Connection):
            def execute(self, sql, parameters=(), /):
                return self.cursor(factory=ObservedCursor).execute(sql, parameters)

        def observe_norm(matrix, *args, **kwargs):
            if matrix.ndim > 1:
                vector_sizes.append(matrix.shape[0])
            return norm(matrix, *args, **kwargs)

        with patch.object(
            provider,
            "embed",
            side_effect=lambda texts: [
                [1.0, 0.0] if text == query else [0.0, 1.0] for text in texts
            ],
        ):
            index = self.build([sample], provider=provider)
            with (
                patch.object(
                    sqlite3,
                    "connect",
                    side_effect=lambda path: connect(path, factory=ObservedConnection),
                ),
                patch.object(np.linalg, "norm", side_effect=observe_norm),
            ):
                for mode, sizes in (("bm25", bm25_sizes), ("vector", vector_sizes)):
                    with self.subTest(mode=mode):
                        hits, total, _ = index.search_page(PageQuery(query, 10, mode), provider)
                        self.assertEqual(sum(sizes), 2049, f"{mode} processed field rows")
                        self.assertLessEqual(max(sizes), 2048, f"{mode} largest scoring batch")
                        self.assertEqual(total, 1)
                        self.assertEqual(
                            [
                                (hit.concept.code, hit.rank, hit.matched_on, hit.score)
                                for hit in hits
                            ],
                            [("C1", 1, "definition", 1.0)],
                        )
        # A single fetched concept can contain more fields than a scoring batch.
        self.assertEqual(vector_groups, [2049])

    def test_bm25_exact_casefold_match_is_injected_and_wins_score_ties(self):
        index = self.build(
            [
                concept("C1", "Other", synonyms=[{"name": "STRASSE"}]),
                concept("C9", "Straße"),
            ]
        )
        hits = index.search("STRASSE", self.provider, mode="bm25", limit=1)
        self.assertEqual(
            [(hit.concept.code, hit.score, hit.matched_on) for hit in hits], [("C9", 1.0, "name")]
        )

    def test_bm25_pages_preserve_code_order_ties_and_absolute_ranks(self):
        index = self.build(
            [concept(code, "Other", synonyms=[{"name": "needle"}]) for code in ("C9", "C1", "C5")]
        )
        # A valid query plan can visit equal matches in insertion order.
        # The public ordering must not depend on the optional lookup index.
        with index._connect() as conn:
            conn.execute("DROP INDEX fields_concept")
        first, total, _ = index.search_page(PageQuery("needle", 1, "bm25"), self.provider)
        second, _, _ = index.search_page(PageQuery("needle", 1, "bm25", offset=1), self.provider)
        self.assertEqual(total, 3)
        self.assertEqual([first[0].concept.code, second[0].concept.code], ["C1", "C5"])
        self.assertEqual([first[0].score, second[0].score], [1.0, 1.0])

        ranked = LocalIndex(self.path / "ranks")
        rows = [concept(f"C{i}", "Same") for i in range(1, 5)]
        ranked.upsert_concepts(normalized(rows), None, self.provider)
        hits, total, _ = ranked.search_page(PageQuery("Same", 2, "bm25", offset=2), self.provider)
        self.assertEqual(([hit.rank for hit in hits], total), ([3, 4], 4))

    def test_bm25_equal_fields_prefer_name_over_synonym_and_definition(self):
        index = self.build(
            [
                concept(
                    "C1",
                    "alpha beta",
                    synonyms=[{"name": "beta alpha"}],
                    definitions=[{"definition": "alpha  beta"}],
                )
            ]
        )
        hits = index.search("alpha", self.provider, mode="bm25")
        self.assertEqual(
            [(hit.concept.code, hit.matched_on, hit.score) for hit in hits], [("C1", "name", 1.0)]
        )

    def test_hybrid_lexical_scores_stay_with_their_concepts_after_a_scan_chunk(self):
        rows = [concept(f"C{i:03}", "noise") for i in range(256)] + [concept("C999", "needle")]
        with patch.object(
            self.provider, "embed", side_effect=lambda texts: [[1.0, 0.0] for _ in texts]
        ):
            index = self.build(rows)
            hits = index.search("needle query", self.provider, mode="hybrid", limit=2)
        self.assertEqual(hits[0].concept.code, "C999")
        self.assertEqual(hits[0].score_components["bm25"], 1.0)
        self.assertEqual(hits[1].score_components["bm25"], 0.0)

    def test_vector_mode_never_reports_a_bm25_component_even_for_exact_names(self):
        for names, has_exact_match in (
            (("Alpha", "Alpha Beta"), True),
            (("Alpha Beta", "Alpha Gamma"), False),
        ):
            with self.subTest(names=names):
                index = self.build([concept("C1", names[0]), concept("C2", names[1])])
                hits = index.search("Alpha", self.provider, mode="vector")
                codes = [hit.concept.code for hit in hits]
                if has_exact_match:
                    self.assertEqual(codes, ["C1", "C2"])
                else:
                    self.assertCountEqual(codes, ["C1", "C2"])
                self.assertEqual([hit.score_components["bm25"] for hit in hits], [0.0, 0.0])

    def test_positive_cosines_normalize_the_weakest_match_to_zero(self):
        provider = HashingEmbeddingProvider(dimensions=2)
        values = {"Alpha": [1.0, 0.0], "Beta": [1.0, 1.0], "query": [1.0, 0.0]}
        with patch.object(provider, "embed", side_effect=lambda texts: [values[t] for t in texts]):
            index = self.build([concept("C1", "Alpha"), concept("C2", "Beta")], provider=provider)
            hits = index.search("query", provider, mode="vector")
        self.assertEqual(
            [(hit.concept.code, hit.score) for hit in hits], [("C1", 1.0), ("C2", 0.0)]
        )

    def test_retirement_filter_reports_no_matches_and_pages_later_matches(self):
        # Concepts carry several fields each, so the scan's arrays must be sized by the
        # fields of the matching concepts only, while the page stays exact.
        index = self.build(
            [
                concept("C1", "Alpha", synonyms=[{"name": "Alpha one"}], active=False),
                concept("C2", "Alpha two", synonyms=[{"name": "Alpha too"}], active=True),
                concept("C3", "Alpha three", active=False),
                concept("C4", "Alpha four", synonyms=[{"name": "Alpha 4"}], active=True),
            ]
        )
        retired_status = "Retired_Concept"
        hits, total, manifest = index.search_page(
            PageQuery("Alpha", 10, "hybrid", retired_status=retired_status), self.provider
        )
        self.assertEqual((hits, total, manifest.concept_count), ([], 0, 4))

        with index._connect() as conn:
            conn.execute(
                "UPDATE concepts SET status = ? WHERE code IN ('C1', 'C3')", (retired_status,)
            )
        first, total, _ = index.search_page(
            PageQuery("Alpha", 1, "vector", retired_status=retired_status), self.provider
        )
        second, _, _ = index.search_page(
            PageQuery("Alpha", 1, "vector", offset=1, retired_status=retired_status), self.provider
        )
        self.assertEqual(total, 2)
        self.assertEqual({hit.concept.code for hit in first + second}, {"C1", "C3"})
