"""Enforce the owner's zero High/Critical rule, including unfixable findings."""

import argparse
import json
import sys
from pathlib import Path

if __package__:
    from scripts.advisory_gate import report_findings
else:
    # Existing workflows also execute this file directly, with scripts/ on sys.path.
    from advisory_gate import report_findings

SEVERITIES = ("UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL")


def _vulnerability(value: object) -> dict:
    if not isinstance(value, dict) or value.get("Severity") not in SEVERITIES:
        raise ValueError("Scan vulnerability has no known severity")
    if not all(
        isinstance(value.get(key), str) and value[key] for key in ("VulnerabilityID", "PkgName")
    ):
        raise ValueError("Scan vulnerability has no identity")
    return value


def _vulnerabilities(value: object) -> list[dict]:
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("Target"), str)
        or not value["Target"]
    ):
        raise ValueError("Scan result has no target")
    entries = value.get("Vulnerabilities", [])
    if not isinstance(entries, list):
        raise ValueError("Scan vulnerabilities must be an array")
    return [_vulnerability(item) for item in entries]


def findings(report: dict) -> list[dict]:
    # Missing evidence must fail rather than look like a clean scan.
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("Results"), list)
        or not report["Results"]
    ):
        raise ValueError("Scan has no package results")
    return [
        item
        for result in report["Results"]
        for item in _vulnerabilities(result)
        if item["Severity"] in {"HIGH", "CRITICAL"}
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--enforce", choices=("true", "false"), default="true")
    parser.add_argument("--output-advisories", action="store_true")
    args = parser.parse_args()
    try:
        blocked = findings(json.loads(args.report.read_text()))
        for item in blocked:
            print(f"{item['Severity']} {item['VulnerabilityID']} {item['PkgName']}")
        print(f"Publication gate: {len(blocked)} High/Critical findings (fixable or not)")
        return report_findings(
            len(blocked), "Image scan", args.enforce == "true", args.output_advisories
        )
    except OSError, ValueError:
        print(
            "::error::Image scan evidence is missing or invalid; rerun the scan before publishing.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
