"""Bounded properties for common response parsing and the Form-by-ID interception."""

import json
import string
import unittest

from hypothesis import given, settings
from hypothesis import strategies as st

from nci_sip_mcp.cadsr import _form_absence
from nci_sip_mcp.errors import PlatformError
from nci_sip_mcp.upstream import parse_upstream_json

type JsonValue = bool | int | str | list[JsonValue] | dict[str, JsonValue] | None

TEXT = st.text(max_size=24)
NON_TEXT_SCALARS = st.none() | st.booleans() | st.integers(-(2**31), 2**31 - 1)
SCALARS = NON_TEXT_SCALARS | TEXT
# Lowercase keys cannot randomly turn generic content into a tagged error envelope.
KEYS = st.text(alphabet=string.ascii_lowercase, max_size=12)


def _json_level(children: st.SearchStrategy[JsonValue]) -> st.SearchStrategy[JsonValue]:
    return SCALARS | st.lists(children, max_size=3) | st.dictionaries(KEYS, children, max_size=3)


JSON_DEPTH_TWO = _json_level(_json_level(SCALARS))
CONTENT = st.one_of(
    _json_level(JSON_DEPTH_TWO),
    st.builds(lambda data: {"data": data, "apiResponse": {"type": "W"}}, JSON_DEPTH_TWO),
    st.builds(
        lambda severity: {"resourceType": "OperationOutcome", "issue": [{"severity": severity}]},
        st.sampled_from(("warning", "information")) | NON_TEXT_SCALARS,
    ),
)
NON_NULL_FORMS = st.booleans() | TEXT | st.lists(SCALARS, max_size=3)
OTHER_ENVELOPES = (
    st.none()
    | TEXT
    | st.just({})
    | st.builds(lambda kind: {"type": kind}, st.just("I") | NON_TEXT_SCALARS)
)
OTHER_STATUSES = st.sampled_from((None, 201, 202, 204, 404, 500))


def _body(value: JsonValue) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


class UpstreamParsingTest(unittest.TestCase):
    @settings(max_examples=64)
    @given(CONTENT)
    def test_content_keeps_its_json_values_and_types(self, content):
        payload = _body(content)
        self.assertLessEqual(len(payload), 16 * 1024)
        # Compare JSON types as well as equality: Python considers True and 1 equal.
        self.assertEqual(_body(parse_upstream_json(payload, "EVS /fixture")), payload)

    @settings(max_examples=64)
    @given(data=JSON_DEPTH_TWO, message=TEXT)
    def test_webmethods_error_overrides_other_content(self, data, message):
        payload = _body({"data": data, "apiResponse": {"type": "E", "message": message}})
        with self.assertRaises(PlatformError) as raised:
            parse_upstream_json(payload, "caDSR /fixture")
        self.assertEqual(raised.exception.code, "upstream_unavailable")
        self.assertIn("webMethods error envelope", raised.exception.message)

    @settings(max_examples=64)
    @given(
        severity=st.sampled_from(("error", "fatal")),
        malformed_severity=NON_TEXT_SCALARS,
        error_first=st.booleans(),
    )
    def test_fhir_error_is_not_hidden_by_a_malformed_issue(
        self, severity, malformed_severity, error_first
    ):
        issues = [{"severity": malformed_severity}, {"severity": severity}]
        if error_first:
            issues.reverse()
        payload = _body({"resourceType": "OperationOutcome", "issue": issues})
        with self.assertRaises(PlatformError) as raised:
            parse_upstream_json(payload, "EVS /fixture")
        self.assertEqual(raised.exception.code, "upstream_unavailable")
        self.assertIn("FHIR OperationOutcome", raised.exception.message)

    @settings(max_examples=64)
    @given(st.binary(max_size=512))
    def test_arbitrary_bytes_produce_decoded_content_or_a_classified_failure(self, payload):
        try:
            content = parse_upstream_json(payload, "EVS /fixture")
        except PlatformError as error:
            self.assertEqual(error.code, "upstream_unavailable")
        else:
            # Use ASCII escaping here because untagged JSON can contain escaped surrogates.
            self.assertEqual(
                json.dumps(content, sort_keys=True), json.dumps(json.loads(payload), sort_keys=True)
            )


class FormInterceptionTest(unittest.TestCase):
    @settings(max_examples=64)
    @given(
        public_id=st.integers(1, 2**31 - 1).map(str),
        message=TEXT,
        non_null_form=NON_NULL_FORMS,
        other_envelope=OTHER_ENVELOPES,
        other_status=OTHER_STATUSES,
    )
    def test_form_intercepts_only_the_exact_success_status_and_error_shape(
        self, public_id, message, non_null_form, other_envelope, other_status
    ):
        error = {"type": "E", "message": message}
        absent = _body({"form": None, "apiResponse": error})
        with self.assertRaises(PlatformError) as raised:
            _form_absence(public_id, absent, 200)
        self.assertEqual(raised.exception.code, "not_found")
        self.assertEqual(raised.exception.details, {"identifiers": [public_id]})
        for status, payload in (
            (other_status, absent),
            (200, _body({"apiResponse": error})),
            (200, _body({"form": non_null_form, "apiResponse": error})),
            (200, _body({"form": None, "apiResponse": other_envelope})),
            (200, _body({"form": None})),
        ):
            self.assertIsNone(_form_absence(public_id, payload, status))

    @settings(max_examples=64)
    @given(prefix=st.sampled_from((b"!", b'"\xff', b"<html>")), suffix=st.binary(max_size=506))
    def test_malformed_form_bytes_defer_to_the_common_error(self, prefix, suffix):
        payload = prefix + suffix
        self.assertIsNone(_form_absence("123", payload, 200))
        with self.assertRaises(PlatformError) as raised:
            parse_upstream_json(payload, "caDSR /fixture")
        self.assertEqual(raised.exception.code, "upstream_unavailable")
