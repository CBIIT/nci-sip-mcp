import sys
import types
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nci_sip_mcp.context import HashingEmbeddingProvider, create_embedding_provider
from nci_sip_mcp.errors import InputValidationError
from nci_sip_mcp.validation import (
    validate_ncit_code,
    validate_ncit_codes,
    validate_search,
    validate_traversal,
)


class ValidationTest(unittest.TestCase):
    def test_operator_refusals_list_the_exact_search_modes_and_traversal_choices(self):
        cases = (
            (lambda: validate_search("tumor", 1, "invalid"), "Search mode", "bm25, hybrid, vector"),
            (
                lambda: validate_traversal(["C1"], "invalid", 1, 10, 10, None),
                "Traversal direction",
                "both, in, out",
            ),
            (
                lambda: validate_traversal(["C1"], "out", 1, 10, 10, ["invalid"]),
                "Edge type",
                "association, child, descendant, inverse_association, inverse_role, parent, role",
            ),
        )
        for invoke, argument, allowed in cases:
            with self.subTest(argument=argument):
                with self.assertRaises(InputValidationError) as raised:
                    invoke()
                self.assertEqual(str(raised.exception), f"{argument} must be one of: {allowed}")

    def test_codes_are_normalized_and_deduplicated_in_order(self):
        self.assertEqual(validate_ncit_code(" c3262 "), "C3262")
        self.assertEqual(validate_ncit_codes(["c40704", " C3262 ", "C40704"]), ["C40704", "C3262"])

    def test_code_must_be_c_followed_by_digits_only(self):
        arabic_digits = "C١٢"  # noqa: RUF001 - digits that are not ASCII must be rejected
        for code in (
            "",
            "C",
            "3262",
            "C12/children",
            "C12?x=1",
            "C1\n2",
            "C12 3",
            "oops",
            arabic_digits,
            None,
        ):
            with self.subTest(code=code):
                with self.assertRaises(InputValidationError) as raised:
                    validate_ncit_code(code)
                self.assertEqual(
                    raised.exception.details, {"parameter": "code", "reason": str(raised.exception)}
                )
        with self.assertRaises(InputValidationError) as raised:
            validate_ncit_codes([])
        self.assertEqual(
            raised.exception.details,
            {"parameter": "codes", "reason": "At least one NCIt code is required"},
        )

    def test_search_arguments_are_normalized(self):
        self.assertEqual(validate_search(" tumor ", 1, "BM25"), ("tumor", 1, "bm25"))
        self.assertEqual(validate_search("tumor", 100, "hybrid"), ("tumor", 100, "hybrid"))

    def test_search_rejects_blank_query_bad_limit_and_unknown_mode(self):
        for parameter, arguments in (
            ("query", (" ", 10, "hybrid")),
            ("limit", ("tumor", 0, "hybrid")),
            ("limit", ("tumor", 101, "hybrid")),
            ("limit", ("tumor", -1, "hybrid")),
            ("limit", ("tumor", True, "hybrid")),
            ("limit", ("tumor", "10", "hybrid")),
            ("mode", ("tumor", 10, "fuzzy")),
            ("mode", ("tumor", 10, "")),
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(InputValidationError) as raised:
                    validate_search(*arguments)
                self.assertEqual(
                    raised.exception.details,
                    {"parameter": parameter, "reason": str(raised.exception)},
                )

    def test_traversal_arguments_are_normalized(self):
        self.assertEqual(
            validate_traversal(
                ["c3262", "C3262"], "OUT", 0, 1, 1, ["Role", "role", " child "], [" Has_Finding "]
            ),
            (["C3262"], "out", ["role", "child"], ["Has_Finding"]),
        )
        self.assertEqual(
            validate_traversal(["C3262"], "both", 4, 10, 10, None), (["C3262"], "both", None, None)
        )
        self.assertEqual(
            validate_traversal(["C3262"], "in", 1, 10, 10, [], []), (["C3262"], "in", None, None)
        )

    def test_traversal_rejects_each_invalid_argument(self):
        valid = {
            "start_codes": ["C3262"],
            "direction": "out",
            "max_depth": 1,
            "max_nodes": 10,
            "max_edges": 10,
            "edge_types": None,
            "relationship_names": None,
        }
        for field, value in (
            ("start_codes", []),
            ("start_codes", ["oops"]),
            ("direction", "sideways"),
            ("max_depth", -1),
            ("max_depth", True),
            ("max_depth", 1.5),
            ("max_nodes", 0),
            ("max_nodes", True),
            ("max_edges", 0),
            ("edge_types", ["unknown"]),
            ("relationship_names", [" "]),
            ("relationship_names", ["Has_Finding", " "]),
            ("relationship_names", [None]),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises(InputValidationError) as raised:
                    validate_traversal(**dict(valid, **{field: value}))
                self.assertEqual(
                    raised.exception.details, {"parameter": field, "reason": str(raised.exception)}
                )

    def test_start_codes_must_fit_the_effective_node_limit(self):
        def traversal(count, max_nodes):
            return validate_traversal(
                [f"C{number}" for number in range(1, count + 1)], "out", 1, max_nodes, 10, None
            )

        self.assertEqual(len(traversal(2, 2)[0]), 2)
        self.assertEqual(len(traversal(1000, 5000)[0]), 1000)
        for count, limit in ((2, 1), (3, 2)):
            with self.subTest(count=count, limit=limit):
                with self.assertRaisesRegex(
                    InputValidationError,
                    rf"^{count} start codes exceed the node limit of {limit} "
                    r"\(max_nodes, at most 1000\)$",
                ) as raised:
                    traversal(count, limit)
                self.assertEqual(raised.exception.details["parameter"], "start_codes")
        # Codes are counted after duplicates are removed.
        with self.assertRaisesRegex(InputValidationError, "^3 start codes"):
            validate_traversal(["C1", "c1", "C2", "C3"], "out", 1, 2, 10, None)
        # max_nodes is clamped to 1,000, and the message names that limit.
        with self.assertRaisesRegex(InputValidationError, "1001 start codes .* node limit of 1000"):
            traversal(1001, 5000)


class EmbeddingConfigurationTest(unittest.TestCase):
    def test_hashing_provider_is_the_default_pair(self):
        provider = create_embedding_provider(" Hashing ", "hashing")

        self.assertEqual((provider.name, provider.model), ("hashing", "hashing-128"))
        self.assertEqual(len(provider.embed(["tumor"])[0]), 128)

    def test_provider_and_model_must_agree(self):
        for provider, model in (
            ("hashing", "all-MiniLM-L6-v2"),
            ("sentence-transformers", "hashing"),
            ("sentence-transformers", " "),
            ("unknown", "hashing"),
        ):
            with (
                self.subTest(provider=provider, model=model),
                self.assertRaises(ValueError) as raised,
            ):
                create_embedding_provider(provider, model)
            self.assertIn("NCI_SIP_EMBEDDING_", str(raised.exception))

    def test_hashing_reports_the_minimum_dimension_when_zero_is_refused(self):
        with self.assertRaisesRegex(ValueError, r"(?i)\bdimensions must be at least 1\b"):
            HashingEmbeddingProvider(0)

    def test_one_dimension_provider_embeds_unit_and_zero_vectors(self):
        nonblank, blank = HashingEmbeddingProvider(1).embed(["tumor", ""])
        self.assertEqual(len(nonblank), 1)
        self.assertEqual(abs(nonblank[0]), 1.0)
        self.assertEqual(blank, [0.0])

    def test_blank_text_embeds_to_the_zero_vector(self):
        self.assertEqual(HashingEmbeddingProvider(4).embed(["  ", ""]), [[0.0] * 4] * 2)

    def test_sentence_transformers_provider_wraps_the_named_model(self):
        snapshot = "/cache/models--a-model/snapshots/" + "a" * 40

        class FakeModel:
            def __init__(self, name, *, local_files_only=False):
                # The model is loaded from its cached snapshot, never by name.
                if (name, local_files_only) != (snapshot, True):
                    raise OSError("Only the cached snapshot may be loaded")
                self.name = name

            def encode(self, texts, normalize_embeddings, show_progress_bar=True):
                # Like the library, it takes a list and returns rows that are not lists.
                if not isinstance(texts, list):
                    raise TypeError(type(texts))
                if show_progress_bar:
                    raise ValueError("Progress output would corrupt structured diagnostics")
                return [(len(text), int(normalize_embeddings), len(self.name)) for text in texts]

        library = types.SimpleNamespace(SentenceTransformer=FakeModel)
        hub = types.SimpleNamespace(
            snapshot_download=lambda name, *, local_files_only, cache_dir: snapshot
        )
        with patch.dict(sys.modules, {"sentence_transformers": library, "huggingface_hub": hub}):
            provider = create_embedding_provider("Sentence-Transformers", "a-model")

        self.assertEqual((provider.name, provider.model), ("sentence-transformers", "a-model"))
        # The named model is loaded and asked for unit vectors.
        vectors = provider.embed(iter(["ab", "c"]))
        self.assertEqual(
            [row.tolist() for row in vectors],
            [[2.0, 1.0, float(len(snapshot))], [1.0, 1.0, float(len(snapshot))]],
        )
        self.assertEqual({row.dtype.str for row in vectors}, {"<f4"})

    def test_missing_embeddings_extra_is_explained(self):
        # Each import is forced to fail with the other present: no dependence on the environment.
        present = types.SimpleNamespace(
            SentenceTransformer=lambda *args, **kwargs: None,
            snapshot_download=lambda name, *, local_files_only, cache_dir: "snapshot",
        )
        for missing, other in (
            ("sentence_transformers", "huggingface_hub"),
            ("huggingface_hub", "sentence_transformers"),
        ):
            with self.subTest(missing=missing):
                with (
                    patch.dict(sys.modules, {missing: None, other: present}),
                    self.assertRaises(RuntimeError) as raised,
                ):
                    create_embedding_provider("sentence-transformers", "all-MiniLM-L6-v2")

                self.assertIn("'embeddings' extra", str(raised.exception))
                self.assertIn(f"Import failed: {raised.exception.__cause__}", str(raised.exception))
                self.assertIn(missing, str(raised.exception))

    def test_installed_embeddings_library_without_the_model_export_explains_the_failure(self):
        library = types.ModuleType("sentence_transformers")
        library.__file__ = "/fixture/sentence_transformers.py"
        with (
            TemporaryDirectory() as model_dir,
            patch.dict(sys.modules, {"sentence_transformers": library}),
            self.assertRaises(RuntimeError) as raised,
        ):
            create_embedding_provider("sentence-transformers", model_dir)

        self.assertIn(
            "https://github.com/CBIIT/nci-sip-mcp/blob/main/QUICKSTART.md#install",
            str(raised.exception),
        )
        self.assertIn(
            "cannot import name 'SentenceTransformer' from 'sentence_transformers' "
            "(/fixture/sentence_transformers.py)",
            str(raised.exception),
        )


if __name__ == "__main__":
    unittest.main()
