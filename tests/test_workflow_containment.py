"""Containment follows each workflow's purpose: only Local run may reach live EVS.

Each job's containment text is pinned exactly by its own workflow test; this module ties the two
jobs to the production defaults they replace and runs the recorder verdicts and the stopped-
recorder check against the real programs, on loopback only.
"""

import ast
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

import yaml

from nci_sip_mcp import installer
from nci_sip_mcp.config import BASE_URL_VARIABLES, DEFAULT_EVS_BASE_URL, PRODUCTION_BASE_URLS

ROOT = Path(__file__).parent.parent
INSTALLER = "local-installer.yml"
LOCAL_RUN = "local-run.yml"
JOBS = {INSTALLER: "local-installer", LOCAL_RUN: "local-run"}
SHARED_RECORDINGS = {
    "cadsr_base_url": "http://127.0.0.1:8767/cadsr",
    "cadsr_ftp_url": "http://127.0.0.1:8767/cadsr-ftp",
    "ssis_sparql_url": "http://127.0.0.1:8767/ssis-sparql",
}
EVS_RECORDINGS = {
    "evs_base_url": "http://127.0.0.1:8767/evs",
    "evs_fhir_base_url": "http://127.0.0.1:8767/evs-fhir",
}
# The staging caDSR API is no production default, but CI must not reach it either.
STAGE_HOST = "cadsrapi-stage.cancer.gov"
VERDICT = "<<'PY'\nimport re, sys\n"
EVS_HOST = urlsplit(DEFAULT_EVS_BASE_URL).hostname


def job(name):
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    return workflow["jobs"][JOBS[name]]


def run_texts(name):
    return [step["run"] for step in job(name)["steps"] if "run" in step]


def step_run(name, marker):
    (run,) = [step["run"] for step in job(name)["steps"] if marker in step.get("run", "")]
    return run


def recorded_urls(name):
    return SHARED_RECORDINGS | EVS_RECORDINGS if name == INSTALLER else SHARED_RECORDINGS


def verdict(name):
    """The Python heredoc that judges the recorder log."""

    run = step_run(name, VERDICT)
    return run[run.index(VERDICT) + len("<<'PY'\n") :].split("\nPY\n", 1)[0]


def contained_hosts(name):
    return {urlsplit(PRODUCTION_BASE_URLS[key]).hostname for key in recorded_urls(name)} | {
        STAGE_HOST
    }


def run_verdict(code, log):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "requests.log"
        path.write_text(log, encoding="utf-8")
        return subprocess.run(  # noqa: S603 - the test's own interpreter and a temporary file
            [sys.executable, "-c", code, str(path)], capture_output=True, check=False
        ).returncode


def send(port, method, path):
    """One request to the empty recorder, which answers every path the tests send with an error."""

    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        direct.open(request, timeout=5).close()
    except HTTPError as error:
        error.close()


def recorded_log(*requests):
    """The stderr log of a real loopback http.server after the given (method, path) requests."""

    with tempfile.TemporaryDirectory() as directory:
        log_path = Path(directory) / "requests.log"
        served = Path(directory) / "empty"
        served.mkdir()
        with log_path.open("wb") as log:
            server = subprocess.Popen(  # noqa: S603 - the test's own interpreter, loopback only
                [
                    sys.executable,
                    "-u",
                    "-m",
                    "http.server",
                    "0",
                    "--bind",
                    "127.0.0.1",
                    "--directory",
                    str(served),
                ],
                cwd=directory,
                stdout=subprocess.PIPE,
                stderr=log,
                text=True,
            )
            try:
                banner = server.stdout.readline()  # "Serving HTTP on 127.0.0.1 port N (...)"
                port = int(banner.split(" port ")[1].split()[0])
                for method, path in requests:
                    send(port, method, path)
            finally:
                server.terminate()
                server.wait(timeout=10)
                server.stdout.close()
        return log_path.read_text(encoding="utf-8")


class WorkflowContainmentTest(unittest.TestCase):
    def test_only_local_run_leaves_evs_on_its_live_defaults(self):
        evs_defaults = {
            key for key, url in PRODUCTION_BASE_URLS.items() if urlsplit(url).hostname == EVS_HOST
        }
        for name in JOBS:
            with self.subTest(workflow=name):
                urls = recorded_urls(name)
                live = evs_defaults if name == LOCAL_RUN else set()
                self.assertEqual(PRODUCTION_BASE_URLS.keys() - urls.keys(), live)
                expected = {BASE_URL_VARIABLES[key]: url for key, url in urls.items()}
                if name == INSTALLER:
                    expected["NCI_SIP_UPSTREAM_MODE"] = "fixture"
                env = dict(job(name)["env"])
                proxies = env.pop("no_proxy")
                self.assertEqual(env, expected)
                self.assertEqual(
                    set(proxies.split(",")),
                    {"127.0.0.1", "localhost", "::1"} | contained_hosts(name),
                )

    def test_both_jobs_backstop_exactly_their_contained_hosts(self):
        for name in JOBS:
            with self.subTest(workflow=name):
                text = step_run(name, 'hosts="')
                (hosts,) = [line for line in text.splitlines() if line.startswith("hosts=")]
                self.assertEqual(
                    set(hosts.removeprefix("hosts=").strip('"').split()), contained_hosts(name)
                )

    def test_both_jobs_record_on_the_recorded_port_and_judge_exactly_the_recorded_paths(self):
        for name in JOBS:
            with self.subTest(workflow=name):
                urls = recorded_urls(name)
                (port,) = {urlsplit(url).port for url in urls.values()}
                paths = sorted(urlsplit(url).path.removeprefix("/") for url in urls.values())
                start = f"python3 -m http.server {port} --bind 127.0.0.1 "
                self.assertEqual(sum(start in run for run in run_texts(name)), 1)
                (rule,) = [
                    line for line in verdict(name).splitlines() if line.startswith("allowed = ")
                ]
                pattern = ast.literal_eval(
                    rule.removeprefix("allowed = re.compile(").removesuffix(")")
                )
                alternatives, suffix = pattern.split(")", 1)
                self.assertEqual(sorted(alternatives.removeprefix("/(").split("|")), paths)
                self.assertEqual(suffix, r"(/\S*)?")

    def test_each_verdict_requires_its_expected_reads_and_rejects_other_requests(self):
        shared = recorded_log(("GET", "/cadsr"), ("HEAD", "/ssis-sparql/query"))
        installer = shared + recorded_log(("GET", "/evs"))
        post = recorded_log(("POST", "/cadsr"))
        for name, good, wrong_evs in (
            (INSTALLER, installer, shared),
            (LOCAL_RUN, shared, installer),
        ):
            code = verdict(name)
            with self.subTest(workflow=name, case="expected requests"):
                self.assertEqual(run_verdict(code, good), 0, good)
            failing = {
                "a POST": good + post,
                "a 404 for another method": good.replace('"HEAD /ssis-sparql', '"PUT /ssis-sparql'),
                "wrong EVS containment": wrong_evs,
                "no GET /cadsr": good.replace('"GET /cadsr ', '"GET /cadsr-ftp '),
                "a path beyond a recorded one": good.replace('"HEAD /ssis-sparql', '"HEAD /cadsrx'),
                "an unknown line": good + "Traceback (most recent call last):\n",
                "a non-404 status": good.replace('/query HTTP/1.1" 404', '/query HTTP/1.1" 200'),
            }
            for case, log in failing.items():
                with self.subTest(workflow=name, case=case):
                    self.assertNotEqual(run_verdict(code, log), 0, log)

    def test_stopped_recorder_yields_the_exact_record_local_installer_requires(self):
        run = step_run(INSTALLER, "unreachable.json")
        (statement,) = [line for line in run.splitlines() if line.startswith("assert record == ")]
        expected = ast.literal_eval(
            statement.removeprefix("assert record == ").removesuffix(", record")
        )
        # Keep the refusal endpoint owned without listening until the check finishes.
        # The existing connect timeout bounds a connection that is not refused immediately.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            closed = probe.getsockname()[1]
            # Use fixture mode and the config's own names so neither URL can fall back to live.
            environment = {
                "no_proxy": "127.0.0.1",
                "NCI_SIP_UPSTREAM_MODE": "fixture",
                BASE_URL_VARIABLES["evs_base_url"]: f"http://127.0.0.1:{closed}/evs",
                BASE_URL_VARIABLES["cadsr_base_url"]: f"http://127.0.0.1:{closed}/cadsr",
            }
            output = io.StringIO()
            with patch.dict(os.environ, environment), redirect_stdout(output):
                code = installer.main(["check", "--target", "local"])
        self.assertEqual((code, json.loads(output.getvalue())), (1, expected))
