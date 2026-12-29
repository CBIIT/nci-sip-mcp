"""Containment follows each workflow's purpose: only Local run prepares live EVS inputs.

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
from nci_sip_mcp.config import BASE_URL_VARIABLES, PRODUCTION_BASE_URLS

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


def job(name):
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    return workflow["jobs"][JOBS[name]]


def run_texts(name):
    return [step["run"] for step in job(name)["steps"] if "run" in step]


def step_run(name, marker):
    (run,) = [step["run"] for step in job(name)["steps"] if marker in step.get("run", "")]
    return run


def recorded_urls(name):
    evs = EVS_RECORDINGS if name == INSTALLER else {"evs_base_url": EVS_RECORDINGS["evs_base_url"]}
    return SHARED_RECORDINGS | evs


def verdict(name):
    """The Python heredoc that judges the recorder log."""

    run = step_run(name, VERDICT)
    return run[run.index(VERDICT) + len("<<'PY'\n") :].split("\nPY\n", 1)[0]


def contained_hosts(name):
    return {urlsplit(PRODUCTION_BASE_URLS[key]).hostname for key in recorded_urls(name)} | {
        STAGE_HOST
    }


def run_verdict(name, log, *, with_index=False):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "requests.log"
        path.write_text(log, encoding="utf-8")
        args = [str(path), str(with_index).lower()] if name == LOCAL_RUN else [str(path)]
        return subprocess.run(  # noqa: S603 - the test's own interpreter and a temporary file
            [sys.executable, "-c", verdict(name), *args], capture_output=True, check=False
        ).returncode


def send(port, method, path):
    """One request to the empty recorder, which answers every path the tests send with an error."""

    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        direct.open(request, timeout=5).close()
    except HTTPError as error:
        error.close()


def recorded_log(*requests, sample_paths=()):
    """The stderr log of a real loopback http.server after the given (method, path) requests."""

    with tempfile.TemporaryDirectory() as directory:
        log_path = Path(directory) / "requests.log"
        served = Path(directory) / "empty"
        served.mkdir()
        for endpoint in sample_paths:
            path = served / endpoint.lstrip("/").split("?", 1)[0]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("[]", encoding="utf-8")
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
    def test_local_run_matrix_contains_evs_rest_and_local_installer_contains_both_evs_apis(self):
        for name in JOBS:
            with self.subTest(workflow=name):
                urls = recorded_urls(name)
                live = {"evs_fhir_base_url"} if name == LOCAL_RUN else set()
                self.assertEqual(PRODUCTION_BASE_URLS.keys() - urls.keys(), live)
                expected = {BASE_URL_VARIABLES[key]: url for key, url in urls.items()}
                if name == INSTALLER:
                    expected["NCI_SIP_UPSTREAM_MODE"] = "fixture"
                env = dict(job(name)["env"])
                proxies = env.pop("no_proxy")
                if name == LOCAL_RUN:
                    # The exact shared outputs have their own test.
                    env.pop("EVS_RELEASE")
                    env.pop("EVS_REACHABLE")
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
        prefixes = {
            INSTALLER: r"/(evs|evs-fhir|cadsr|cadsr-ftp|ssis-sparql)(/\S*)?",
            # Local run permits the exact prerequisite path /evs, not an EVS prefix.
            LOCAL_RUN: r"/(cadsr|cadsr-ftp|ssis-sparql)(/\S*)?",
        }
        for name, expected_prefixes in prefixes.items():
            with self.subTest(workflow=name):
                urls = recorded_urls(name)
                (port,) = {urlsplit(url).port for url in urls.values()}
                start = f"python3 -m http.server {port} --bind 127.0.0.1 "
                self.assertEqual(sum(start in run for run in run_texts(name)), 1)
                (rule,) = [
                    line for line in verdict(name).splitlines() if line.startswith("allowed = ")
                ]
                pattern = ast.literal_eval(
                    rule.removeprefix("allowed = re.compile(").removesuffix(")")
                )
                self.assertEqual(pattern, expected_prefixes)

    def test_each_verdict_requires_its_expected_reads_and_rejects_other_requests(self):
        shared = recorded_log(("GET", "/cadsr"), ("HEAD", "/ssis-sparql/query"))
        prerequisites = shared + recorded_log(("GET", "/evs"))
        post = recorded_log(("POST", "/cadsr"))
        for name in JOBS:
            with self.subTest(workflow=name, case="expected requests"):
                self.assertEqual(run_verdict(name, prerequisites), 0, prerequisites)
            failing = {
                "a POST": prerequisites + post,
                "a 404 for another method": prerequisites.replace(
                    '"HEAD /ssis-sparql', '"PUT /ssis-sparql'
                ),
                "no GET /evs": shared,
                "no GET /cadsr": prerequisites.replace('"GET /cadsr ', '"GET /cadsr-ftp '),
                "a path beyond a recorded one": prerequisites.replace(
                    '"HEAD /ssis-sparql', '"HEAD /cadsrx'
                ),
                "an unknown line": prerequisites + "Traceback (most recent call last):\n",
                "a non-404 status": prerequisites.replace(
                    '/query HTTP/1.1" 404', '/query HTTP/1.1" 200'
                ),
            }
            for case, log in failing.items():
                with self.subTest(workflow=name, case=case):
                    self.assertNotEqual(run_verdict(name, log), 0, log)

    def test_local_run_recorder_requires_the_build_and_both_servers_to_discover_release(self):
        metadata = "/sample/api/v1/metadata/terminologies?terminology=ncit&latest=true&tag=monthly"
        concepts = (
            "/sample/api/v1/concept/ncit_26.06e?list=C3262%2CC2991%2CC40704%2CC153397%2CC116938"
            "&include=summary%2Cdefinitions%2Csynonyms%2Cproperties"
        )
        sample = (metadata, concepts)
        build = (("GET", "/cadsr"), ("GET", "/evs"), ("GET", metadata), ("GET", concepts))
        discovery = (("GET", metadata),)
        requests = build + discovery * 2
        complete = recorded_log(*requests, sample_paths=sample)
        self.assertEqual(run_verdict(LOCAL_RUN, complete, with_index=True), 0, complete)
        missing = recorded_log(*build, *discovery, sample_paths=sample)
        self.assertEqual(run_verdict(LOCAL_RUN, missing, with_index=True), 1, missing)
        self.assertEqual(run_verdict(LOCAL_RUN, complete), 1, complete)
        for path in ("/evs/api/v1/concept/ncit", concepts.replace("C3262", "C123")):
            with self.subTest(path=path):
                bad = recorded_log(*requests, ("GET", path), sample_paths=sample)
                self.assertEqual(run_verdict(LOCAL_RUN, bad, with_index=True), 1, bad)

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
