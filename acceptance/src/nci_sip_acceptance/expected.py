"""The expected outcomes of the fixture-mode run: the ratchet CI holds the server to.

    pdm run acceptance-expected check acceptance/fixture.json
    pdm run acceptance-expected update acceptance/fixture.json

`acceptance/expected/fixture.json` maps the id of every test to its outcome in the report's own
vocabulary (report.py), and holds nothing else, so a reworded failure is not a change. `check`
compares a report with it and exits with 1 on any difference: a test with another outcome, a
test the report lacks, a test the expected outcomes lack. `update` rewrites the file from a
report, for a change that moves outcomes on purpose; the diff of the file is then what the
review reads. When a supplied base outcome map contains passes that the current expected map no
longer contains as passes, `check` also requires exact base-SHA-bound transition declarations.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeIs, get_args

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from nci_sip_acceptance.record import FIXTURES
from nci_sip_acceptance.report import NonPassingOutcome, is_outcome, load_report

if TYPE_CHECKING:
    from collections.abc import Iterable

EXPECTED = FIXTURES.parent / "expected" / "fixture.json"
COMPACT_PARITY_NODES = (
    "tests/test_cadsr.py::test_a_form_returns_its_modules_and_its_status_unchanged_a_retired_one_too[latest]",
    "tests/test_cadsr.py::test_an_unknown_form_answered_inside_an_http_200_is_not_found",
    "tests/test_crosscutting.py::test_a_call_without_release_names_the_resolved_ncit_release[get_concept]",
    "tests/test_crosscutting.py::test_a_result_validates_against_the_declared_output_schema[get_concept]",
    "tests/test_crosscutting.py::test_an_error_validates_against_the_declared_output_schema[get_concept]",
    "tests/test_crosscutting.py::test_an_unavailable_platform_is_an_upstream_error[get_concept]",
    "tests/test_evs.py::test_a_search_continuation_refuses_a_different_reported_subset",
    "tests/test_evs.py::test_mapset_entries_page_with_the_detail_version_and_no_release",
    "tests/test_protocol.py::test_a_correlation_identifier_goes_upstream_and_comes_back",
)
# Include all cases of these requirement families, including future parameter rows.
COMPACT_PARITY_FAMILIES = frozenset(
    {
        # P-1, P-2, P-6, P-12: compact catalogue, schemas and stability.
        "tests/test_protocol.py::test_tools_list_names_the_tools_of_the_profile_and_no_other",
        "tests/test_protocol.py::test_every_output_schema_admits_the_error_record_and_refuses_a_malformed_one",
        "tests/test_protocol.py::test_tools_list_is_the_same_after_a_content_call",
        "tests/test_protocol.py::test_tools_list_is_the_same_while_the_platform_is_unavailable",
        "tests/test_protocol.py::test_each_tool_takes_the_parameters_the_specification_names",
        # X-7: provenance and traversal metadata.
        "tests/test_crosscutting.py::test_every_item_carries_its_provenance",
        "tests/test_crosscutting.py::test_an_item_reached_by_traversal_says_how",
        "tests/test_evs.py::test_a_discovered_release_identifies_the_concept_and_its_provenance",
        "tests/test_evs.py::test_property_filters_return_the_platform_page",
        "tests/test_evs.py::test_subset_code_and_star_preserve_the_platform_page",
        # X-13: target cache hints.
        "tests/test_crosscutting.py::test_a_release_pinned_result_may_be_cached",
        "tests/test_crosscutting.py::test_a_cadsr_result_is_cached_as_what_it_holds_says",
        # X-20: defaults and structured error details.
        "tests/test_crosscutting.py::test_a_left_out_argument_is_its_stated_default",
        "tests/test_error_details.py::test_a_release_mismatch_keeps_verified_versions_and_marks_only_received_omissions",
        "tests/test_error_details.py::test_retry_after_is_exact_source_text_or_an_explicit_withheld_key",
        # X-23: identifier validation and encoding before I/O.
        "tests/test_crosscutting.py::test_an_identifier_off_its_stated_form_is_refused_before_any_request_carries_it",
        "tests/test_crosscutting.py::test_a_code_of_a_terminology_without_a_stated_form_goes_upstream_as_one_segment",
    }
)
ABSENT_FROM_REPORT = "(not in the report)"
ABSENT_FROM_EXPECTED = "(not in the expected outcomes)"
type AbsenceOutcome = Literal["absent"]
ABSENT: AbsenceOutcome = get_args(AbsenceOutcome.__value__)[0]
SHA = re.compile(r"[0-9a-f]{40}")
HINT = (
    "If the change is on purpose, run `pdm run acceptance-expected update "
    "acceptance/fixture.json` on the report of a fixture-mode run and commit "
    "`acceptance/expected/fixture.json`."
)

type ApprovalAfter = NonPassingOutcome | AbsenceOutcome


@dataclass(frozen=True, slots=True)
class Approval:
    """One declared base/test/transition record."""

    base_sha: str
    test: str
    before: Literal["passed"]
    after: ApprovalAfter
    reason: str
    reference: str


def outcomes_of(report: dict[str, Any]) -> dict[str, str]:
    """The outcome of every test of a fixture-mode report, by test id."""

    tests = report.get("tests")
    if not isinstance(tests, dict):
        raise ValueError("fixture report tests must be an object")
    outcomes = {}
    for nodeid, test in sorted(tests.items()):
        if not isinstance(test, dict):
            raise ValueError("fixture report tests must map test IDs to result objects")
        outcome = test.get("outcome")
        if not isinstance(outcome, str) or not is_outcome(outcome):
            raise ValueError("fixture report test has an unknown outcome")
        outcomes[nodeid] = outcome
    return outcomes


def read_outcomes(path: Path, label: str) -> dict[str, str]:
    """Read one outcome map and validate its closed values at the file boundary."""

    value: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return dict(_outcome(item, label) for item in value.items())


def _outcome(item: tuple[str, object], label: str) -> tuple[str, str]:
    test, outcome = item
    if not isinstance(outcome, str):
        raise ValueError(f"{label} must map test strings to outcome strings")
    if not is_outcome(outcome):
        raise ValueError(f"{label} has an unknown outcome: {outcome}")
    return test, outcome


def _string_fields(row: object, keys: set[str]) -> dict[str, str]:
    if not isinstance(row, dict):
        raise ValueError("each approval must be an object")
    if set(row) != keys:
        raise ValueError("each approval must have exactly the six documented fields")
    fields = {}
    for key in keys:
        value = row[key]
        if not isinstance(value, str):
            raise ValueError("every approval field must be a string")
        fields[key] = value
    return fields


def _approval(row: object) -> Approval:
    keys = {"base_sha", "test", "before", "after", "reason", "reference"}
    fields = _string_fields(row, keys)
    if SHA.fullmatch(fields["base_sha"]) is None:
        raise ValueError("base_sha must be 40 lowercase hexadecimal characters")
    before = fields["before"]
    if before != "passed":
        raise ValueError("approval transition has an unknown outcome")
    after = _approval_after(fields["after"])
    if not all(fields[key].strip() for key in ("test", "reason", "reference")):
        raise ValueError("test, reason and reference must be nonempty")
    return Approval(
        fields["base_sha"], fields["test"], before, after, fields["reason"], fields["reference"]
    )


def _approval_after(value: str) -> ApprovalAfter:
    if not _is_approval_after(value):
        raise ValueError("approval transition has an unknown outcome")
    return value


def _is_approval_after(value: str) -> TypeIs[ApprovalAfter]:
    return value == ABSENT or (is_outcome(value) and value != "passed")


def _approval_rows(value: object) -> list[object]:
    if not isinstance(value, dict):
        raise ValueError("root must be an object")
    if set(value) != {"version", "approvals"}:
        raise ValueError("root must contain exactly version and approvals")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("version must be integer 1")
    rows = value["approvals"]
    if not isinstance(rows, list):
        raise ValueError("approvals must be a list")
    return rows


def read_approvals(path: Path) -> list[Approval]:
    """Read exact approval records, rejecting ambiguity for one base and test."""

    text = path.read_text(encoding="utf-8")
    _reject_duplicate_keys(yaml.compose(text, Loader=yaml.SafeLoader))
    value: object = yaml.safe_load(text)
    approvals = [_approval(row) for row in _approval_rows(value)]
    identities = [(row.base_sha, row.test) for row in approvals]
    if len(identities) != len(set(identities)):
        raise ValueError("a base and test may have only one approval")
    return approvals


def _reject_duplicate_keys(node: Node | None) -> None:
    _visit_yaml_node(node, set())


def _visit_yaml_node(node: Node | None, visited: set[int]) -> None:
    if node is None:
        return
    identity = id(node)
    if identity in visited:
        raise ValueError("YAML aliases are not allowed")
    visited.add(identity)
    if isinstance(node, MappingNode):
        _check_mapping(node, visited)
    elif isinstance(node, SequenceNode):
        for value in node.value:
            _visit_yaml_node(value, visited)


def _check_mapping(node: MappingNode, visited: set[int]) -> None:
    keys: set[str] = set()
    for key, value in node.value:
        _visit_yaml_node(key, visited)
        key_text = _mapping_key_text(key)
        if key_text in keys:
            raise ValueError(f"duplicate mapping key: {key_text}")
        keys.add(key_text)
        _visit_yaml_node(value, visited)


def _mapping_key_text(key: Node) -> str:
    if not isinstance(key, ScalarNode):
        raise ValueError("mapping keys must be scalars")
    if key.tag == "tag:yaml.org,2002:merge":
        raise ValueError("YAML merge keys are not allowed")
    return key.value


def regressions(base: dict[str, str], current: dict[str, str]) -> list[tuple[str, str]]:
    """Base passes whose current expected outcome is no longer passed."""

    return [
        (test, current.get(test, ABSENT))
        for test, outcome in sorted(base.items())
        if outcome == "passed" and current.get(test) != "passed"
    ]


def historical_check(
    base: dict[str, str], current: dict[str, str], approvals: list[Approval], base_sha: str
) -> tuple[int, str]:
    """Require exact declarations for regressions from one supplied base outcome map and SHA."""

    changed = regressions(base, current)
    required = _required_transitions(changed)
    supplied = _supplied_transitions(approvals, base_sha)
    missing = sorted(required - supplied)
    stale = sorted(supplied - required)
    lines = list(
        filter(
            None,
            (
                _difference_line(
                    missing, "regression", "regressions", "from passed needs approval"
                ),
                _difference_line(stale, "approval", "approvals", "stale for this base"),
            ),
        )
    )
    if lines:
        return 1, "\n".join(lines) + "\n"
    return 0, f"Approved {len(changed)} regressions from passed outcomes.\n"


def _required_transitions(changed: list[tuple[str, str]]) -> set[tuple[str, str, str]]:
    return {(test, "passed", after) for test, after in changed}


def _supplied_transitions(approvals: list[Approval], base_sha: str) -> set[tuple[str, str, str]]:
    return {(row.test, row.before, row.after) for row in approvals if row.base_sha == base_sha}


def _difference_line(
    rows: list[tuple[str, str, str]], singular: str, plural: str, description: str
) -> str | None:
    if not rows:
        return None
    noun = (plural, singular)[len(rows) == 1]
    names = ", ".join(row[0] for row in rows)
    if description.startswith("stale"):
        return f"Remove {len(rows)} stale {noun} for this base: {names}"
    return f"{len(rows)} {noun} {description}: {names}"


def differences(expected: dict[str, str], actual: dict[str, str]) -> list[tuple[str, str, str]]:
    """Each test whose outcome differs, with the one expected and the one found, in test order."""

    return [
        (nodeid, expected.get(nodeid, ABSENT_FROM_EXPECTED), actual.get(nodeid, ABSENT_FROM_REPORT))
        for nodeid in sorted(expected.keys() | actual.keys())
        if expected.get(nodeid) != actual.get(nodeid)
    ]


def _cell(text: str) -> str:
    return "`" + text.replace("|", "\\|") + "`"


def render(rows: Iterable[tuple[str, str, str]]) -> str:
    """The differences as Markdown: a table and the hint on how to accept them."""

    lines = ["| Test | Expected | Actual |", "|---|---|---|"]
    lines += [f"| {_cell(test)} | {expected} | {actual} |" for test, expected, actual in rows]
    return "\n".join(lines) + "\n"


def compact_parity_node(node: str) -> bool:
    return node in COMPACT_PARITY_NODES or node.partition("[")[0] in COMPACT_PARITY_FAMILIES


def _compact_expected(expected: dict[str, str]) -> dict[str, str]:
    missing = COMPACT_PARITY_FAMILIES - {node.partition("[")[0] for node in expected}
    if missing:
        raise ValueError(f"missing compact parity families: {', '.join(sorted(missing))}")
    selected = {*COMPACT_PARITY_NODES, *(node for node in expected if compact_parity_node(node))}
    return {node: expected[node] for node in selected}


def _fixture_outcomes(report_path: Path, *, compact_parity: bool = False) -> dict[str, str]:
    report = load_report(report_path, "fixture")
    if report.get("compact_parity", False) is not compact_parity:
        raise ValueError(
            "check --compact-parity requires a compact-parity report"
            if compact_parity
            else "a compact-parity report requires check --compact-parity"
        )
    return outcomes_of(report)


def _check_with_current(
    expected_path: Path, report_path: Path, *, compact_parity: bool = False
) -> tuple[int, str, dict[str, str]]:
    expected = read_outcomes(expected_path, "expected outcomes")
    if compact_parity:
        expected = _compact_expected(expected)
    actual = _fixture_outcomes(report_path, compact_parity=compact_parity)
    found = differences(expected, actual)
    if not found:
        return 0, f"All {len(actual)} tests have the outcome expected.\n", expected
    heading = f"{len(found)} of {len(actual | expected)} tests differ from the expected outcomes.\n"
    guidance = (
        "Do not update the typed expected outcomes from a compact report."
        if compact_parity
        else HINT
    )
    return 1, f"{heading}\n{render(found)}\n{guidance}\n", expected


def update(expected_path: Path, report_path: Path) -> int:
    """Rewrite the expected outcomes from a report; the number of tests written."""

    written = _fixture_outcomes(report_path)
    expected_path.parent.mkdir(parents=True, exist_ok=True)
    expected_path.write_text(json.dumps(written, indent=2) + "\n", encoding="utf-8")
    return len(written)


def _historical_options(options: argparse.Namespace) -> tuple[Path, str, Path] | None:
    if options.base is None:
        if options.base_sha is not None or options.approvals is not None:
            raise SystemExit("--base, --base-sha and --approvals must be used together")
        return None
    if options.base_sha is None or options.approvals is None:
        raise SystemExit("--base, --base-sha and --approvals must be used together")
    return options.base, options.base_sha, options.approvals


def _valid_base(path: Path) -> dict[str, str]:
    try:
        return read_outcomes(path, "base expected outcomes")
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise SystemExit(f"Invalid base expected outcomes: {error}") from error


def _valid_approvals(path: Path) -> list[Approval]:
    try:
        return read_approvals(path)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"Invalid regression approvals: {error}") from error


def _valid_check(
    expected_path: Path, report_path: Path, *, compact_parity: bool = False
) -> tuple[int, str, dict[str, str]]:
    try:
        return _check_with_current(expected_path, report_path, compact_parity=compact_parity)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Invalid expected outcomes or fixture report: {error}") from error


def _run_check(options: argparse.Namespace, historical: tuple[Path, str, Path] | None) -> int:
    status, text, current = _valid_check(
        options.expected, options.report, compact_parity=options.compact_parity
    )
    if status or historical is None:
        sys.stdout.write(text)
        return status
    base_path, base_sha, approvals_path = historical
    if SHA.fullmatch(base_sha) is None:
        raise SystemExit("--base-sha must be 40 lowercase hexadecimal characters")
    status, historical_text = historical_check(
        _valid_base(base_path), current, _valid_approvals(approvals_path), base_sha
    )
    sys.stdout.write(f"All {len(current)} tests have the outcome expected.\n{historical_text}")
    return status


def _run_update(options: argparse.Namespace, historical: tuple[Path, str, Path] | None) -> int:
    if historical is not None:
        raise SystemExit("historical arguments apply only to check")
    try:
        count = update(options.expected, options.report)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Invalid expected outcomes or fixture report: {error}") from error
    sys.stdout.write(f"Wrote the outcomes of {count} tests to {options.expected}.\n")
    return 0


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare a report with the expected outcomes.")
    parser.add_argument("command", choices=["check", "update"])
    parser.add_argument("report", type=Path, help="the report of a fixture-mode run")
    parser.add_argument("--expected", type=Path, default=EXPECTED, help="the expected outcomes")
    parser.add_argument("--base", type=Path, help="the supplied base expected outcomes")
    parser.add_argument("--base-sha", help="the commit identifying the supplied base")
    parser.add_argument("--approvals", type=Path, help="the declared regression approvals")
    parser.add_argument(
        "--compact-parity", action="store_true", help="compare the fixed compact subset"
    )
    options = parser.parse_args(arguments)
    historical = _historical_options(options)
    if options.compact_parity and (options.command != "check" or historical is not None):
        parser.error("--compact-parity is for a read-only check without historical arguments")
    if options.command == "update":
        return _run_update(options, historical)
    return _run_check(options, historical)


if __name__ == "__main__":
    raise SystemExit(main())
