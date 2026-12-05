"""Generated properties of continuation tokens over their valid and refusal domains (#657).

Slice 1 of #618: test-only assurance for nci_sip_mcp.cursor. These properties are expected to hold;
they are not a regression for a known defect, and they are not fuzzing in Scorecard's sense.
"""

import base64
import json
import string
import unittest

from hypothesis import given
from hypothesis import strategies as st

from nci_sip_mcp.cursor import MAX_CURSOR_LENGTH, Position, decode, encode
from nci_sip_mcp.errors import InputValidationError

# Bounded so a valid record cannot exceed the token limit: at most 4 keys of 1-8 ASCII letters,
# scalars or lists of at most 3 scalars, text of at most 16 characters (each at most a 12-character
# JSON escape). Worst case: 2,393 bytes of arguments + 83 of record = 2,476 JSON bytes, which
# base64-encode to 3,304 characters, below MAX_CURSOR_LENGTH (8,192). Reviewed on #657 7226833575.
SCALARS = st.none() | st.booleans() | st.integers(-(2**31), 2**31) | st.text(max_size=16)
VALUES = SCALARS | st.lists(SCALARS, max_size=3)
ARGUMENTS = st.dictionaries(
    st.text(alphabet=string.ascii_letters, min_size=1, max_size=8), VALUES, max_size=4
)
OFFSETS = st.integers(1, 2**31)
BUILDS = st.text(alphabet="0123456789abcdef", min_size=32, max_size=32)
# Finite, so the encoder's own JSON integer limits are never what a refusal case exercises.
BAD_OFFSETS = st.integers(-(2**31), 0) | st.just(True) | st.just(False)
BAD_BUILDS = (
    st.text(alphabet="0123456789abcdef", min_size=31, max_size=31)
    | st.text(alphabet="0123456789abcdef", min_size=33, max_size=33)
    | st.text(alphabet="0123456789abcdefABCDEF", min_size=32, max_size=32).filter(
        lambda text: text != text.lower()
    )
)
NOISE = st.text(max_size=MAX_CURSOR_LENGTH + 1) | st.binary(max_size=2048).map(
    lambda raw: base64.urlsafe_b64encode(raw).decode()
)


class CursorRoundTripTest(unittest.TestCase):
    def test_unicode_search_filters_fit_the_existing_cursor_ceiling(self):
        arguments = {
            "tool": "search_concepts",
            "terminology": "ncit",
            "release": "26.09d",
            "query": "é" * 1000,
            "mode": "lexical",
            "limit": 1,
            "retired": "include",
            "property": "FDA_UNII_Code",
            "propertyValue": "R16CO5Y76E",
            "subset": "C157225",
        }
        token = encode(arguments, 1)
        self.assertLessEqual(len(token), MAX_CURSOR_LENGTH)
        self.assertEqual(decode(token, arguments), Position(1))

    def test_legacy_escaped_json_tokens_still_continue_the_same_arguments(self):
        arguments = {"query": "é", "propertyValue": "R16CO5Y76E"}
        token = base64.urlsafe_b64encode(
            json.dumps({"v": 1, "arguments": arguments, "offset": 1}).encode()
        ).decode()
        self.assertEqual(decode(token, arguments), Position(1))

    @given(ARGUMENTS, OFFSETS)
    def test_a_plain_cursor_returns_its_position(self, arguments, offset):
        token = encode(arguments, offset)
        self.assertLessEqual(len(token), MAX_CURSOR_LENGTH)
        self.assertEqual(decode(token, arguments), Position(offset, None))

    @given(ARGUMENTS, OFFSETS, BUILDS)
    def test_an_indexed_cursor_returns_its_position_and_build(self, arguments, offset, build):
        token = encode(arguments, offset, build)
        self.assertLessEqual(len(token), MAX_CURSOR_LENGTH)
        self.assertEqual(decode(token, arguments, indexed=True), Position(offset, build))


class CursorRefusalTest(unittest.TestCase):
    @given(ARGUMENTS, OFFSETS, BUILDS)
    def test_a_build_is_refused_where_no_index_applies(self, arguments, offset, build):
        with self.assertRaises(InputValidationError):
            decode(encode(arguments, offset, build), arguments)

    @given(ARGUMENTS, OFFSETS)
    def test_an_indexed_mode_refuses_a_cursor_without_a_build(self, arguments, offset):
        with self.assertRaises(InputValidationError):
            decode(encode(arguments, offset), arguments, indexed=True)

    @given(ARGUMENTS, OFFSETS, BAD_BUILDS)
    def test_an_indexed_mode_refuses_a_malformed_build(self, arguments, offset, build):
        with self.assertRaises(InputValidationError):
            decode(encode(arguments, offset, build), arguments, indexed=True)

    @given(ARGUMENTS, BAD_OFFSETS)
    def test_a_non_positive_or_boolean_offset_is_refused(self, arguments, offset):
        with self.assertRaises(InputValidationError):
            decode(encode(arguments, offset), arguments)

    @given(ARGUMENTS, ARGUMENTS, OFFSETS)
    def test_a_cursor_does_not_continue_other_arguments(self, arguments, other, offset):
        if other == arguments:
            other = arguments | {"distinct": None} if "distinct" not in arguments else {}
        with self.assertRaises(InputValidationError):
            decode(encode(arguments, offset), other)

    @given(NOISE, ARGUMENTS)
    def test_any_token_decodes_or_is_refused(self, token, arguments):
        try:
            position = decode(token, arguments)
        except InputValidationError:
            return
        self.assertIsInstance(position, Position)
