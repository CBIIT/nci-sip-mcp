"""Generated guarantees for caller text and the encoded request carrying it."""

import json
import string
import unittest
from collections.abc import Callable
from copy import deepcopy
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from hypothesis import given, settings
from hypothesis import strategies as st

from fakes import FakeResponse, release
from nci_sip_mcp.cadsr import CaDSRClient, question_request
from nci_sip_mcp.config import Settings
from nci_sip_mcp.errors import InputValidationError
from nci_sip_mcp.evs import EVSClient, search_request
from nci_sip_mcp.traffic_identity import product_user_agent
from nci_sip_mcp.validation import (
    MAX_DICTIONARY_TEXT,
    MAX_MATCH_TEXT,
    MAX_PERMISSIBLE_VALUES_PER_ENTITY,
    MAX_QUERY_TEXT,
    MAX_QUESTION_TEXT,
    MAX_SAMPLES_PER_COLUMN,
    MAX_SEARCH_FILTER_TEXT,
    validate_input_sizes,
    validate_ncit_code,
)

CHARACTERS = st.sampled_from(("x", "é", "😀", " "))
WIRE_TEXT = st.text(alphabet="é😀 +%&?/☃", max_size=12)
PATH_SEGMENT = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=16)
CODE_DIGITS = st.integers(1, 10**32 - 1).map(str)
FIXTURE_ORIGIN = "https://example.test"
TARGET_CEILING = 7000  # X-24's public ceiling, not the validator's implementation value.


def _entity_values(values: list[str]) -> dict[str, object]:
    return {"entities": [{"name": "first"}, {"name": "second", "permissibleValues": values}]}


def _column_samples(samples: list[str]) -> dict[str, object]:
    return {"columns": [{"name": "first"}, {"name": "second", "sampleValues": samples}]}


TEXT_FIELDS = (
    ("query", MAX_QUERY_TEXT, lambda text: {"query": text}),
    ("entities.permissibleValues", MAX_MATCH_TEXT, lambda text: _entity_values(["keep", text])),
    ("columns.sampleValues", MAX_DICTIONARY_TEXT, lambda text: _column_samples(["keep", text])),
)
LIST_FIELDS = (
    ("entities.permissibleValues", MAX_PERMISSIBLE_VALUES_PER_ENTITY, _entity_values),
    ("columns.sampleValues", MAX_SAMPLES_PER_COLUMN, _column_samples),
)


class InputSizePropertyTest(unittest.TestCase):
    def _assert_size_contract(
        self, arguments: dict[str, object], parameter: str, *, exceeds: bool
    ) -> None:
        original = deepcopy(arguments)
        if exceeds:
            with self.assertRaises(InputValidationError) as raised:
                validate_input_sizes(arguments)
            self.assertEqual(raised.exception.details["parameter"], parameter)
        else:
            validate_input_sizes(arguments)
        self.assertEqual(arguments, original)

    @settings(max_examples=64)
    @given(field=st.sampled_from(TEXT_FIELDS), char=CHARACTERS, side=st.integers(-1, 1))
    def test_text_limits_count_code_points_and_name_the_nested_field(self, field, char, side):
        parameter, limit, arguments = field
        self._assert_size_contract(arguments(char * (limit + side)), parameter, exceeds=side > 0)

    @settings(max_examples=64)
    @given(field=st.sampled_from(LIST_FIELDS), prefix=WIRE_TEXT, side=st.integers(-1, 1))
    def test_list_limits_count_items_without_truncating_the_input(self, field, prefix, side):
        parameter, limit, arguments = field
        values = [f"{prefix}{index}" for index in range(limit + side)]
        self._assert_size_contract(arguments(values), parameter, exceeds=side > 0)


class EncodedTargetPropertyTest(unittest.TestCase):
    def _assert_encoded_boundary(
        self,
        url_for: Callable[[str], str],
        send: Callable[[str], object],
        prefix: str,
        *,
        field: str,
        expected_path: str,
        expected_query: Callable[[str], dict[str, list[str]]],
        text_limit: int,
        body_for: Callable[[str], bytes],
    ) -> None:
        prefix = "+&" + prefix  # These characters must stay in the value, not query syntax.
        start = len(url_for(prefix).removeprefix(FIXTURE_ORIGIN).encode("ascii"))
        self.assertLess(start, TARGET_CEILING - 1)
        for size in range(TARGET_CEILING - 1, TARGET_CEILING + 2):
            # One supplementary code point adds twelve percent-encoded ASCII bytes.
            glyphs, singles = divmod(size - start, 12)
            text = prefix + "😀" * glyphs + "x" * singles
            target = url_for(text).removeprefix(FIXTURE_ORIGIN)
            actual_size = len(target.encode("ascii"))
            self.assertEqual(actual_size, size)
            self.assertLessEqual(len(text), text_limit)
            with patch(
                "nci_sip_mcp.http_client._open", return_value=FakeResponse(body_for(text))
            ) as opened:
                if size > TARGET_CEILING:
                    with self.assertRaises(InputValidationError) as raised:
                        send(text)
                    self.assertEqual(
                        raised.exception.details,
                        {
                            "parameter": field,
                            "reason": f"Encoded request target is {actual_size} bytes; "
                            f"use at most {TARGET_CEILING} bytes",
                        },
                    )
                    opened.assert_not_called()
                else:
                    send(text)
                    [attempt] = opened.call_args_list
                    actual_target = attempt.args[0].selector
                    self.assertEqual(actual_target, target)
                    # The shared builder budgets the padding, not the expected wire fields.
                    actual = urlsplit(actual_target)
                    self.assertEqual(actual.path, expected_path)
                    self.assertEqual(
                        parse_qs(actual.query, keep_blank_values=True, strict_parsing=True),
                        expected_query(text),
                    )

    @settings(max_examples=64)
    @given(prefix=WIRE_TEXT, gateway=PATH_SEGMENT, version=PATH_SEGMENT, queryless=st.booleans())
    def test_evs_counts_the_full_pinned_target_for_query_or_property_value(
        self, prefix, gateway, version, queryless
    ):
        selected = release(f"fixture-{version}")
        client = EVSClient(f"{FIXTURE_ORIGIN}/{gateway}", user_agent=product_user_agent())
        property_code, other_value, subset = "ExampleProperty", "short value", "*"

        def arguments(text: str):
            return {
                "query": None if queryless else text,
                "mode": "lexical",
                "offset": 0,
                "limit": 10,
                "status": "Retired_Concept",
                "property": property_code,
                "property_value": text if queryless else other_value,
                "subset": subset,
            }

        def expected_query(text: str) -> dict[str, list[str]]:
            query = {
                "type": ["contains"],
                "include": ["minimal,highlights"],
                "fromRecord": ["0"],
                "pageSize": ["10"],
                "conceptStatus": ["Retired_Concept"],
                "property": [property_code],
                "value": [text if queryless else other_value],
                "subset": [subset],
            }
            if not queryless:
                query["term"] = [text]
            return query

        def search_body(text: str) -> bytes:
            parameters = {
                "property": [property_code],
                "value": text if queryless else other_value,
                "subset": [subset],
                "conceptStatus": ["Retired_Concept"],
            }
            return json.dumps({"total": 0, "parameters": parameters}).encode()

        self._assert_encoded_boundary(
            lambda text: client.uri(
                *search_request(selected.pinned_terminology, **arguments(text))
            ),
            lambda text: client.search_concepts(selected, **arguments(text)),
            prefix,
            field="propertyValue" if queryless else "query",
            expected_path=f"/{gateway}/api/v1/concept/ncit_fixture-{version}/search",
            expected_query=expected_query,
            text_limit=MAX_SEARCH_FILTER_TEXT if queryless else MAX_QUERY_TEXT,
            body_for=search_body,
        )

    @settings(max_examples=64)
    @given(prefix=WIRE_TEXT, gateway=PATH_SEGMENT)
    def test_cadsr_names_question_text_and_counts_the_full_encoded_target(self, prefix, gateway):
        client = CaDSRClient(
            Settings(cadsr_base_url=f"{FIXTURE_ORIGIN}/{gateway}"),
            user_agent=product_user_agent(),
        )
        self._assert_encoded_boundary(
            lambda text: client.http.url(*question_request(text)),
            client.get_by_question_text,
            prefix,
            field="questionText",
            expected_path=f"/{gateway}/NCIAPI/1.0/api/DataElements/ReferenceDocument",
            expected_query=lambda text: {
                "documentText": [text],
                "documentType": ["Preferred Question Text"],
                "headerOnly": ["true"],
            },
            text_limit=MAX_QUESTION_TEXT,
            body_for=lambda _text: b'{"DataElements":[]}',
        )


class NcitNormalizationPropertyTest(unittest.TestCase):
    @settings(max_examples=64)
    @given(
        digits=CODE_DIGITS,
        letter=st.sampled_from(("c", "C")),
        padding=st.text(alphabet=" \t\n\u2003", max_size=12),
    )
    def test_case_and_whitespace_variants_normalize_to_the_same_ncit_code(
        self, digits, letter, padding
    ):
        normalized = validate_ncit_code(f"{padding}{letter}{digits}{padding}")
        self.assertEqual(normalized, f"C{digits}")
        self.assertEqual(validate_ncit_code(normalized), normalized)

    @settings(max_examples=64)
    @given(digits=CODE_DIGITS, prefix=st.sampled_from(("C0", "C ", "D", "\uff23")))
    def test_non_codes_are_refused_with_the_named_parameter(self, digits, prefix):
        with self.assertRaises(InputValidationError) as raised:
            validate_ncit_code(prefix + digits, "conceptCode")
        self.assertEqual(raised.exception.details["parameter"], "conceptCode")
