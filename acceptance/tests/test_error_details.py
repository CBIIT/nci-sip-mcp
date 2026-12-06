"""Checkable error details distinguish source omission from withheld source values."""

import json

import pytest

from nci_sip_acceptance.results import error_code


def _scenario_cases(group, cases):
    return [
        pytest.param(
            expected,
            id=name,
            marks=pytest.mark.scenario(f"error-details/{group}-{name}"),
        )
        for name, expected in cases
    ]


@pytest.mark.tool("get_concepts")
@pytest.mark.requirement("X-3", "X-15", "X-20")
@pytest.mark.parametrize(
    "expected",
    _scenario_cases(
        "served",
        [
            ("valid", {"served": ["7", "Release-1_2.3", "Z99"]}),
            ("invalid", {"withheld": ["served"]}),
            ("empty", {"withheld": ["served"]}),
            ("nontext", {"withheld": ["served"]}),
            ("absent", {}),
            ("partial", {"served": ["26.08e", "26.09d"], "withheld": ["served"]}),
            ("credential", {"withheld": ["served"]}),
        ],
    ),
)
def test_a_release_mismatch_keeps_verified_versions_and_marks_only_received_omissions(
    tools, pinned, expected
):
    # Given batch content with valid, missing or unusable version fields, when the caller
    # requests a pin, then the error retains every verified source version and names withheld keys.
    result = tools.call("get_concepts", pinned | {"codes": ["C4817", "C12578", "C116977"]})

    assert error_code(result) == "release_mismatch", result.content
    assert result.content["error"].get("details") == {
        "requested": pinned["release"],
        "source": "evs",
        **expected,
    }
    assert "acceptance-licence-key" not in json.dumps(result.content) + tools.process.written()


@pytest.mark.tool("get_data_element")
@pytest.mark.requirement("X-3", "X-15", "X-20", "X-21")
@pytest.mark.parametrize(
    "expected",
    _scenario_cases(
        "registry",
        [
            ("identifier", {"withheld": ["served"]}),
            ("empty", {"withheld": ["served"]}),
            ("absent", {}),
            ("credential", {"withheld": ["served"]}),
        ],
    ),
)
def test_a_registry_mismatch_does_not_invent_a_served_identifier_form(tools, expected):
    # Given a published registry pin but unconfirmed content, when an element is requested,
    # then no caDSR served-identifier form is invented, and only supplied omissions are marked.
    result = tools.call(
        "get_data_element", {"publicId": "2200604", "registryRelease": "2026.07.02"}
    )

    assert error_code(result) == "release_mismatch", result.content
    assert result.content["error"].get("details") == {
        "requested": "2026.07.02",
        "source": "cadsr",
        **expected,
    }
    assert "acceptance:credential" not in json.dumps(result.content) + tools.process.written()


@pytest.mark.tool("get_concept")
@pytest.mark.requirement("X-15", "X-20")
@pytest.mark.parametrize(
    "expected",
    _scenario_cases(
        "retry",
        [
            ("absent", {}),
            ("empty", {"withheld": ["retryAfter"]}),
            ("invalid", {"withheld": ["retryAfter"]}),
            ("ows", {"withheld": ["retryAfter"]}),
            ("digits", {"retryAfter": "0007"}),
            ("imf", {"retryAfter": "Sun, 06 Nov 1994 08:49:37 GMT"}),
            ("rfc850", {"retryAfter": "Sunday, 06-Nov-94 08:49:37 GMT"}),
            ("asctime", {"retryAfter": "Sun Nov  6 08:49:37 1994"}),
            ("credential", {"withheld": ["retryAfter"]}),
        ],
    ),
)
def test_retry_after_is_exact_source_text_or_an_explicit_withheld_key(tools, pinned, expected):
    # Given a terminal HTTP refusal, when its Retry-After is absent, invalid or RFC 9110 text,
    # then callers distinguish absence from withholding and valid spellings remain unchanged.
    result = tools.call("get_concept", pinned | {"code": "C4817"})

    assert error_code(result) == "upstream_unavailable", result.content
    assert result.content["error"].get("details") == {
        "surface": "evs",
        "attempts": 1,
        "status": 429,
        **expected,
    }
    assert "acceptance-licence-key" not in json.dumps(result.content) + tools.process.written()
