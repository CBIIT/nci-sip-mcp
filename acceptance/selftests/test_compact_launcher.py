"""The parity CLI launches the real stdio server in compact mode."""

import json
import shlex
import sys
from pathlib import Path

from pdm_launch import pdm_run

ACCEPTANCE = Path(__file__).resolve().parents[1]
NODE = (
    "tests/test_crosscutting.py::"
    "test_a_result_validates_against_the_declared_output_schema[get_concept]"
)


def test_compact_parity_launches_the_real_dispatcher_and_marks_the_report(tmp_path):
    report_path = tmp_path / "compact.json"
    server = shlex.join([str(Path(sys.executable).with_name("nci-sip-mcp")), "serve"])

    # This node calls EVS through loopback fixtures, without using the prepared index.
    ran = pdm_run(
        "env",
        "NCI_SIP_ACCEPTANCE_PREPARE=true",
        f"NCI_SIP_ACCEPTANCE_SERVER={server}",
        sys.executable,
        "-m",
        "pytest",
        NODE,
        "--compact-parity",
        f"--report={report_path}",
        f"--basetemp={tmp_path / 'suite'}",
        cwd=ACCEPTANCE,
        timeout=60,
    )

    assert ran.returncode == 0, ran.stdout + ran.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["compact_parity"] is True
    assert {node: row["outcome"] for node, row in report["tests"].items()} == {NODE: "passed"}
