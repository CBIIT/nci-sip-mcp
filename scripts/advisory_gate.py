"""Validate audit evidence; only verified findings may become nonblocking PR warnings."""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Literal, get_args

AuditKind = Literal["pip", "npm"]
AuditVerdict = Literal["none", "found"]
NPM_SEVERITIES = ("info", "low", "moderate", "high", "critical")
# npm's audit JSON format; a new version needs a reviewed report contract.
NPM_AUDIT_REPORT_VERSION = 2


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("Audit record must be an object")
    return value


def _array(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("Audit inventory must be an array")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Audit identity must be nonempty text")
    return value


def _integer(value: object, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError("Audit count is invalid")
    return value


def _dependency_count(value: object) -> int:
    row = _object(value)
    for key in ("name", "version"):
        _text(row.get(key))
    if "skip_reason" in row or "error" in row:
        raise ValueError("A dependency was not audited")
    vulnerabilities = _array(row.get("vulns"))
    for item in vulnerabilities:
        _text(_object(item).get("id"))
    return len(vulnerabilities)


def pip_findings(value: object) -> int:
    report = _object(value)
    dependencies = _array(report.get("dependencies"))
    _array(report.get("fixes"))
    if not dependencies or "error" in report:
        raise ValueError("Python audit has no complete dependency inventory")
    return sum(_dependency_count(row) for row in dependencies)


def _npm_counts(value: object) -> dict[str, int]:
    metadata = _object(value)
    _integer(_object(metadata.get("dependencies")).get("total"), 1)
    counts = _object(metadata.get("vulnerabilities"))
    levels = {name: _integer(counts.get(name)) for name in NPM_SEVERITIES}
    if _integer(counts.get("total")) != sum(levels.values()):
        raise ValueError("Npm vulnerability inventory is incomplete")
    return levels


def _npm_severity(value: object) -> str:
    severity = _text(_object(value).get("severity"))
    if severity not in NPM_SEVERITIES:
        raise ValueError("Npm vulnerability severity is unknown")
    return severity


def npm_findings(value: object) -> int:
    report = _object(value)
    if (
        "error" in report
        or _integer(report.get("auditReportVersion"), 1) != NPM_AUDIT_REPORT_VERSION
    ):
        raise ValueError("Npm audit did not produce a supported report")
    counts = _npm_counts(report.get("metadata"))
    actual = Counter(_npm_severity(row) for row in _object(report.get("vulnerabilities")).values())
    if any(actual[name] != counts[name] for name in NPM_SEVERITIES):
        raise ValueError("Npm report and vulnerability counts disagree")
    return counts["high"] + counts["critical"]


def _write_report(message: str, verdict: AuditVerdict, output: bool) -> None:
    if output:
        destination = os.environ.get("GITHUB_OUTPUT")
        if not destination:
            raise ValueError("Audit output destination is missing")
        with Path(destination).open("a", encoding="utf-8") as stream:
            stream.write(f"advisories={verdict}\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")


def report_findings(count: int, label: str, enforce: bool, output: bool = False) -> int:
    # A finding blocks its artifact's publication, and a PR only for dependency-bearing paths.
    message = f"{label}: {count} finding(s)" + ("; publishing is blocked." if count else ".")
    verdict: AuditVerdict = "found" if count else "none"
    _write_report(message, verdict, output)
    prefix = ("::error::" if enforce else "::warning::") if count else ""
    print(prefix + message)
    return int(bool(count) and enforce)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=get_args(AuditKind))
    parser.add_argument("report", type=Path)
    parser.add_argument("--exit-code", required=True, type=int)
    parser.add_argument("--enforce", choices=("true", "false"), default="true")
    parser.add_argument("--output-advisories", action="store_true")
    args = parser.parse_args()
    readers = {"pip": pip_findings, "npm": npm_findings}
    try:
        count = readers[args.kind](json.loads(args.report.read_text(encoding="utf-8")))
        if args.exit_code not in (0, 1) or args.exit_code != int(bool(count)):
            raise ValueError("Audit command failed or its verdict disagrees with its report")
        return report_findings(
            count, f"{args.kind} audit", args.enforce == "true", args.output_advisories
        )
    except OSError, ValueError:
        print(
            "::error::Audit evidence is missing or invalid; rerun the audit before publishing.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
