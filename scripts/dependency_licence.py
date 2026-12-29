"""Require a detected licence for every dependency that a pull request adds."""

import json
import os
import sys

UNKNOWN = "Dependency Review did not establish a licence for every graph-reported addition."


def _unlicensed_rows(invalid: object) -> list[object]:
    if not isinstance(invalid, dict) or not isinstance(invalid.get("unlicensed"), list):
        raise ValueError(UNKNOWN)
    if invalid.get("forbidden") != [] or invalid.get("unresolved") != []:
        raise ValueError("Dependency Review reported forbidden or unresolved licences.")
    return invalid["unlicensed"]


def review(base: str, head: str, changes: object, invalid: object) -> None:
    """Log the reviewed graph changes and refuse an addition without a licence."""
    if not isinstance(changes, list) or not all(isinstance(row, dict) for row in changes):
        raise ValueError("Expected one graph change array.")
    print(f"Reviewed {len(changes)} graph changes from {base} to {head}")
    for row in changes:
        # JSON escapes control characters in graph-supplied names and paths.
        print(
            json.dumps(
                {key: row.get(key) for key in ("change_type", "manifest", "package_url", "license")}
            )
        )
    if _unlicensed_rows(invalid):
        raise ValueError(UNKNOWN)


def main() -> int:
    try:
        review(
            os.environ["BASE"],
            os.environ["HEAD"],
            json.loads(os.environ["CHANGES"]),
            json.loads(os.environ["INVALID"]),
        )
    except (KeyError, ValueError) as error:
        print(f"Dependency licence evidence refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
