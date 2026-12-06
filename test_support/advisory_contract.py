"""Independent expected audit command text, shared by workflow contract tests."""

ENFORCE = (
    "${{ github.event_name != 'pull_request' || needs.changes.outputs.dependencies != 'false' }}"
)


def npm_report(severity: str | None = None) -> dict:
    counts = {
        name: int(name == severity) for name in ("info", "low", "moderate", "high", "critical")
    }
    return {
        "auditReportVersion": 2,
        "vulnerabilities": {"fixture": {"severity": severity}} if severity else {},
        "metadata": {
            "dependencies": {"total": 1},
            "vulnerabilities": counts | {"total": int(severity is not None)},
        },
    }


def captured(command: str, filename: str, format_flag: str = "--format=json") -> str:
    return (
        f'set +e\n{command} {format_flag} > "$RUNNER_TEMP/{filename}"\n'
        "audit_exit=$?\nset -e\n"
        'printf \'exit_code=%s\\n\' "$audit_exit" >> "$GITHUB_OUTPUT"\n'
        f'cat "$RUNNER_TEMP/{filename}"\nexit "$audit_exit"\n'
    )


def reporter(kind: str, filename: str) -> str:
    return (
        f'pdm run python -m scripts.advisory_gate {kind} "$RUNNER_TEMP/{filename}" '
        '--exit-code "$AUDIT_EXIT" --enforce "$ENFORCE"'
    )
