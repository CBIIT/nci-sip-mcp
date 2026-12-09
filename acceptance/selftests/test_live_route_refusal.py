"""Live participant selectors must fail before a real pytest runner acquires resources."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = "tests/test_evs.py::test_a_discovered_release_identifies_the_concept_and_its_provenance"
PROGRAM = """
import os, socket, ssl, subprocess, sys, pytest
from pathlib import Path
from nci_sip_acceptance import client, environments
marker = Path(sys.argv[1])
prepare = sys.argv[2] == 'prepare'
arguments = sys.argv[3:]
for key in list(os.environ):
    if key.startswith(('NCI_SIP_', 'NCI_SI_')) or environments.external_runtime_setting(key):
        os.environ.pop(key)
os.environ['NCI_SIP_ACCEPTANCE_MODE'] = 'live'
os.environ['NCI_SIP_ACCEPTANCE_ENVIRONMENT'] = 'evs-only'
if prepare:
    os.environ['NCI_SIP_ACCEPTANCE_PREPARE'] = 'nci-sip-mcp index-sample'
def acquired(*args, **kwargs):
    marker.write_text('resource acquired')
    raise RuntimeError('live preflight acquired a process or socket')
subprocess.Popen = socket.socket = acquired
raise SystemExit(pytest.main(arguments))
"""


@pytest.mark.parametrize(
    ("route", "workers", "message"),
    [("parallel", "2", "live parallel workers"), ("prepare", "0", "live preparation")],
    ids=["parallel", "prepare"],
)
def test_live_participant_routes_refuse_before_runner_or_report_acquisition(
    tmp_path, route, workers, message
):
    marker, report = tmp_path / "acquired", tmp_path / "report.json"
    original = b"preserved prior report"
    report.write_bytes(original)
    result = subprocess.run(  # noqa: S603 - fixed real harness, isolated by acquisition sentinels.
        [
            sys.executable,
            "-c",
            PROGRAM,
            str(marker),
            route,
            NODE,
            "-n",
            workers,
            f"--report={report}",
            "-p",
            "no:rerunfailures",
        ],
        cwd=ROOT / "acceptance",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert not marker.exists(), result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
    assert message in result.stderr
    assert "#480" in result.stderr
    assert report.read_bytes() == original
