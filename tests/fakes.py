"""Shared test doubles and loopback HTTP fixtures; no upstream network access."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import select
import socket
import tempfile
import threading
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from email.message import Message
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from time import monotonic, time
from typing import TYPE_CHECKING
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

import yaml
from mcp.client import Client
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from scripts.benchmark_records import summarize

from nci_sip_mcp.audit import JsonFormatter
from nci_sip_mcp.config import DEFAULT_EXCLUSION_ROLE_CODES, Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.evs import (
    INDEX_INCLUDE,
    LOOKUP_INCLUDE,
    EVSClient,
    EVSNotFoundError,
    verify_content,
)
from nci_sip_mcp.http_auth import HTTPAuthIntegration
from nci_sip_mcp.http_client import HttpClient, RequestPolicyError, UpstreamUnavailableError
from nci_sip_mcp.permissions import Authority, Principal
from nci_sip_mcp.release import ReleaseContext
from nci_sip_mcp.request_policy import Exchange
from nci_sip_mcp.server import create_mcp
from nci_sip_mcp.ssis import CADSR_GRAPH, NCIT_GRAPH, SSISClient

if TYPE_CHECKING:
    from subprocess import Popen

    from scripts.portal_jobs import JobController
from nci_sip_mcp.traffic_identity import product_user_agent

NCIT = "http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#"

# Test cleanup watchdog, not a startup performance requirement. The prior 10,
# 15 and 30 s waits expired under local suite load (#1427).
STARTUP_WATCHDOG_SECONDS = 60
READINESS_LINE_BYTES = 512  # Includes the newline; all launcher records are well below this.
STDERR_TAIL_BYTES = 8192


def child_announcement(process: Popen[bytes], stderr: Path) -> bytes:
    """Wait for one short, flushed readiness line from an owned child."""
    stdout = process.stdout
    if stdout is None:
        raise AssertionError("Child has no readiness pipe")
    deadline = monotonic() + STARTUP_WATCHDOG_SECONDS
    received = bytearray()
    reason = f"exceeded the {READINESS_LINE_BYTES}-byte readiness line limit"
    while len(received) < READINESS_LINE_BYTES:
        remaining = deadline - monotonic()
        if remaining <= 0 or not select.select([stdout], [], [], remaining)[0]:
            reason = f"did not announce readiness within {STARTUP_WATCHDOG_SECONDS} s"
            break
        chunk = os.read(stdout.fileno(), READINESS_LINE_BYTES - len(received))
        if not chunk:
            reason = "closed its pipe without a complete readiness line"
            break
        received.extend(chunk)
        line, newline, _ = received.partition(b"\n")
        if newline:
            return bytes(line)
    with stderr.open("rb") as stream:
        stream.seek(max(0, stream.seek(0, os.SEEK_END) - STDERR_TAIL_BYTES))
        diagnostic = stream.read(STDERR_TAIL_BYTES).decode(errors="replace")
    raise AssertionError(f"Child {reason} (exit={process.poll()}); stderr tail:\n{diagnostic}")


def http_report():
    sample = {
        "elapsedMs": 10,
        "resultBytes": 32,
        "httpRequests": 1,
        "responseCode": "ok",
        "error": False,
        "correlationId": "1" * 32,
        "outboundRequests": None,
        "cacheState": None,
        "serverCommit": None,
        "replica": None,
    }
    case = {"tool": "get_concept", "arguments": {"code": "PRIVATE-CANARY"}, "scenario": None}
    for number, phase in enumerate(("cold", "warm", "warmups"), 1):
        rows = [sample | {"correlationId": str(number) * 32}]
        case[phase] = {"samples": rows, "summary": summarize(rows)}
    return {
        "schema": 1,
        "transport": "streamable-http",
        "mode": "fixture",
        "createdAt": "2026-10-08T10:00:00Z",
        "state": "completed",
        "complete": True,
        "stopReason": None,
        "httpRequests": 5,
        "limits": {
            "max_requests": 20,
            "seconds": 120,
            "timeout": 15,
            "repetitions": 1,
            "warmups": 1,
        },
        "targetSha256": "a" * 64,
        "expectedCases": ["get_concept"],
        "conditions": {
            "cold": "first call in a new session",
            "warm": "after warm-up",
            "timing": "client observed",
            "concurrency": 1,
            "remoteTermination": "unknown",
            "serverTelemetry": "unknown",
        },
        "cases": [case],
    }


@contextmanager
def notify_on_job_save(controller: JobController) -> Iterator[None]:
    save = controller._save

    def save_and_notify() -> None:
        save()
        controller.condition.notify_all()

    with patch.object(controller, "_save", save_and_notify):
        yield


def wait_for_saved_job(controller: JobController, run_id: str, state: str) -> dict:
    path = controller.root / "jobs.json"

    def persisted() -> bool:
        # get() alone can see a terminal state even if the worker has skipped its save.
        rows = json.loads(path.read_text())["jobs"]
        return any(row["run_id"] == run_id and row["state"] == state for row in rows)

    with controller.condition:
        if not controller.condition.wait_for(persisted, timeout=5):
            raise AssertionError(f"Job {run_id} did not save state {state}")
        return controller.get(run_id)


@dataclass
class Reply:
    status: int = 200
    body: bytes = b'{"ok": true}'
    headers: dict = field(default_factory=dict)
    drop: bool = False
    reason: str | None = None  # the status phrase
    declared_length: int | None = None  # Content-Length, where it is not the body's
    raw_response: bytes | None = None


class Handler(BaseHTTPRequestHandler):
    def do_CONNECT(self):
        self.do_GET()

    def do_POST(self):
        self.server.bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.do_GET()

    def do_GET(self):
        self.server.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        reply = self.server.script.pop(0) if self.server.script else Reply()
        if reply.drop:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.write_reply(reply)

    def write_reply(self, reply):
        if reply.raw_response is not None:
            self.wfile.write(reply.raw_response)
            return
        self.send_response(reply.status, reply.reason)
        for name, value in reply.headers.items():
            self.send_header(name, value(self.server) if callable(value) else value)
        length = len(reply.body) if reply.declared_length is None else reply.declared_length
        self.send_header("Content-Length", str(length))
        self.end_headers()
        self.wfile.write(reply.body)

    def log_message(self, *_):
        pass


class ServerTestCase(unittest.TestCase):
    def serve(self, *script):
        """A server that answers with `script` in turn, then with OK; returns it."""
        server = HTTPServer(("127.0.0.1", 0), Handler)
        server.script, server.seen, server.bodies = list(script), [], []
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.url = f"http://127.0.0.1:{server.server_port}"
        return server

    def client(self, server, *, sleep=None, **options):
        settings = {
            "label": "EVS",
            "timeout_seconds": 5,
            "max_attempts": 3,
            "retry_backoff_seconds": 0.25,
            "max_response_bytes": 1000,
            "size_bound": "BOUND",
        } | options
        client = HttpClient(server.url, **settings, user_agent=product_user_agent())
        # An overload hold uses an absolute monotonic expiry. Recording a sleep without
        # advancing the same clock would make the next attempt wait all over again.
        if sleep is None:
            self.waits = []
            self.enterContext(patch("nci_sip_mcp.bounds.monotonic", lambda: sum(self.waits)))
            sleep = self.waits.append
        client.sleep = sleep
        client.jitter = lambda low, high: high
        return client

    def failure(self, client, error=UpstreamUnavailableError, path="/x"):
        with self.assertRaises(error) as raised:
            client.get_json(path)
        return raised.exception


class MCPSessionTestCase(unittest.TestCase):
    """Temporary settings and an in-process MCP client for the server around `self.context`."""

    context: Context

    def setUp(self):
        # Creating an MCPServer installs a root log handler; keep it quiet and
        # take it out again so later tests are not affected.
        root = logging.getLogger()
        self.addCleanup(setattr, root, "handlers", root.handlers[:])
        self.addCleanup(root.setLevel, root.level)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(data_dir=Path(directory.name))

    def session(self, interaction, **options):
        """Run `interaction(client)` against the server over an in-process MCP session."""

        async def run():
            async with Client(create_mcp(self.settings, context=self.context, **options)) as client:
                return await interaction(client)

        return asyncio.run(run())


def element(identifier, version="1"):
    return {
        "id": str(identifier),
        "version": version,
        "name": f"Element {identifier}",
        "labelCount": "1",
        "roles": "objectClass|http%3A%2F%2Fncicb.nci.nih.gov%2Fxml%2Fowl%2FEVS%2F"
        "Thesaurus.owl%23C1|0",
    }


def gdc_map(code="C1"):
    return {
        "targetTerminology": "GDC",
        "targetCode": "diagnosis",
        "targetName": f"Stored {code}",
        "type": "Maps_To",
    }


def bootstrap_roots():
    root = Path(__file__).resolve().parents[1]
    text = (root / "container/pdm-bootstrap-requirements.txt").read_text()
    pins = dict(re.findall(r"^([A-Za-z0-9_.-]+)==([^\s=]+) \\$", text, re.MULTILINE))
    return {name: pins[name] for name in ("pdm", "hishel", "unearth", "virtualenv")}


def workflow_yaml(text):
    """Normalize only external uses SHAs, never identities, commands or other fields."""
    return normalize_action_pins(yaml.safe_load(text))


def normalize_action_pins(value):
    if isinstance(value, list):
        return [normalize_action_pins(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: normalize_action_pins(item) for key, item in value.items()}
    if "uses" in result:
        result["uses"] = normalized_action(result["uses"])
    return result


def normalized_action(action):
    if isinstance(action, str) and not action.startswith(("./", "$/")):
        match = re.fullmatch(r"([^@\s]+)@([a-f0-9]{40})", action)
        if match is None:
            raise AssertionError(f"External action must have a full SHA: {action}")
        return match[1] + "@PIN"
    return action


def action_nodes(node):
    """Visit every YAML uses scalar, including flow mappings; not uses text inside scripts."""
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if key.value == "uses":
                yield value
            else:
                yield from action_nodes(value)
    elif isinstance(node, yaml.SequenceNode):
        for value in node.value:
            yield from action_nodes(value)


def external_action_pins(text):
    pins = []
    for node in action_nodes(yaml.compose(text)):
        action = node.value
        if action.startswith(("./", "$/")):
            continue
        match = re.fullmatch(r"([^@\s]+)@([a-f0-9]{40})", action)
        comment = text[node.end_mark.index :].splitlines()[0]
        version = re.fullmatch(r"\s+# (v[0-9]+(?:\.[0-9]+){2}(?:-[A-Za-z0-9.-]+)?)\s*", comment)
        if match is None or version is None:
            raise AssertionError(f"External action needs a full SHA and version comment: {action}")
        identity = match[1]
        if not (
            identity.startswith(("actions/", "pdm-project/"))
            or identity
            in {
                "ossf/scorecard-action",
                "github/codeql-action/init",
                "github/codeql-action/analyze",
                "github/codeql-action/upload-sarif",
            }
        ):
            raise AssertionError(f"Unapproved action identity: {identity}")
        pins.append((identity, match[2], version[1]))
    return pins


class FakeResponse:
    def __init__(self, payload, headers=None):
        self.payload = payload
        # Header names are case-insensitive, as on a real response.
        self.status = 200
        self.headers = Message()
        for name, value in (headers or {}).items():
            self.headers[name] = value

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, limit):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload[:limit]

    def read1(self, limit):
        payload = self.read(limit)
        self.payload = self.payload[len(payload) :]
        return payload


class FakeIndex:
    """In-memory read snapshots; no storage or operator API."""

    def __init__(self, manifest, hits):
        self.manifest = manifest
        self.hits = hits

    def get_active_manifest(self):
        return self.manifest

    def verify_active(self, provider):
        return self.manifest

    def get_concept_snapshot(self, code):
        concept = next((hit.concept for hit in self.hits if hit.concept.code == code), None)
        return self.manifest, concept

    def search_page(
        self,
        query,
        embedding_provider,
        limit=10,
        mode="hybrid",
        *,
        requested_release=None,
        offset=0,
        build_id=None,
        retired_status=None,
    ):
        hits = [
            hit
            for hit in self.hits
            if retired_status in (None, hit.concept.raw.get("conceptStatus"))
        ]
        return hits[offset : offset + limit], len(hits), self.manifest


class FakeSSIS(SSISClient):
    """Offline graph rows; records the actual remaining query allowance."""

    def __init__(self, settings):
        super().__init__(settings, user_agent=product_user_agent())
        self.graphs = [
            {"graph": NCIT_GRAPH, "version": "26.06e", "date": "June 29, 2026"},
            {"graph": CADSR_GRAPH, "date": "2026-06-01"},
        ]
        self.elements = []
        self.values = []
        self.calls = []
        self.closure_count = 1

    def get_graph_identities(self):
        self.calls.append(("identities",))
        return deepcopy(self.graphs)

    def count_descendant_concepts(self, concept_code):
        self.calls.append(("closure", concept_code))
        return self.closure_count

    def find_data_elements(self, concept_code, *, expand_descendants=False, maximum=1000):
        self.calls.append(("elements", concept_code, expand_descendants, maximum))
        return deepcopy(self.elements[: maximum + 1])

    def find_permissible_values(self, concept_code, *, expand_descendants=False, maximum=1000):
        self.calls.append(("values", concept_code, expand_descendants, maximum))
        return deepcopy(self.values[: maximum + 1])


def catalogue_rows(kind, version="26.06e", terminology="ncit"):
    codes = {"role": DEFAULT_EXCLUSION_ROLE_CODES, "association": ("A1",)}
    return [
        {"code": code, "name": code, "terminology": terminology, "version": version}
        for code in codes[kind]
    ]


# Fields EVS returns only when the `include` parameter asks for them.
OPTIONAL_FIELDS = frozenset(
    {
        "definitions",
        "synonyms",
        "properties",
        "maps",
        "parents",
        "children",
        "roles",
        "inverseRoles",
        "associations",
        "inverseAssociations",
    }
)


def release(version="26.06e", date="2026-06-29", channel="monthly", terminology="ncit"):
    return ReleaseContext(
        terminology=terminology,
        channel=channel,
        version=version,
        date=date,
        pinned_terminology=f"{terminology}_{version}",
    )


def terminology_row(version="26.06e", date="2026-06-29", latest=True, **tags):
    """A row of EVS's terminology listing; the tags default to the monthly channel."""

    return {
        "terminology": "ncit",
        "version": version,
        "date": date,
        "name": f"NCI Thesaurus {version}",
        "terminologyVersion": f"ncit_{version}",
        "latest": latest,
        "tags": tags or {"monthly": "true"},
    }


def concept(code, name=None, version="26.06e", **fields):
    """An EVS concept payload; pass optional fields such as `children=[...]` by name."""

    payload = {
        "code": code,
        "name": name or f"Concept {code}",
        "terminology": "ncit",
        "version": version,
    }
    payload.update(fields)
    return payload


def terminology_row_matches(row, terminology, latest, tag):
    """Whether a listing row passes the filters a listing request names."""

    return (
        terminology in (None, row["terminology"])
        and (row["latest"] or not latest)
        and (tag is None or (row.get("tags") or {}).get(tag) == "true")
    )


class FakeEVS:
    """In-memory stand-in for EVSClient that records the calls it receives.

    `calls` holds (method, terminology, argument) tuples and `includes` the
    include string of each concept request. Like EVS, a concept request returns
    only the optional fields its include string names, and a batch request
    returns only the known concepts. EVS keeps no order in a batch, so the fake
    answers the known concepts in request order rotated by one: code that pairs
    answers with requests by position fails here. Set `errors[method]` to an exception to make
    that method fail. The terminology listing is `rows` when set, otherwise the one latest
    monthly row of `release`; like EVS it honours the `terminology`, `latest` and `tag` filters,
    and it is read afresh on every call.
    """

    def __init__(self, concepts=(), version="26.06e", descendants=None):
        # Joined reads use the owning client's redactor; the fake still issues no HTTP.
        self.http = EVSClient("https://evs.test", user_agent=product_user_agent()).http
        self.release = release(version)
        self.rows = None
        self.concepts = {item["code"]: item for item in concepts}
        self.descendants = descendants or {}
        self.errors = {}
        self.calls = []
        self.includes = []
        self.catalogues = None
        self.max_response_bytes = 1_000_000

    def uri(self, path, params=None):
        query = "?" + urlencode(params, doseq=True) if params else ""
        return f"https://evs.test{path}{query}"

    def _record(self, method, terminology=None, argument=None):
        self.calls.append((method, terminology, argument))
        if method in self.errors:
            raise self.errors[method]

    def _concept(self, code, include):
        wanted = set(include.split(","))
        if "summary" in wanted:
            wanted |= {"definitions", "synonyms", "properties"}
        dropped = OPTIONAL_FIELDS - wanted
        return {key: value for key, value in self.concepts[code].items() if key not in dropped}

    def get_api_version(self):
        self._record("get_api_version")
        return {"version": "test"}

    def get_mapsets(self):
        self._record("get_mapsets")
        return []

    def get_mapset_detail(self, path):
        raise AssertionError(f"Unexpected mapset detail request: {path}")

    def get_mapset_entries(self, path, code, offset, limit):
        raise AssertionError(f"Unexpected mapset page request: {path}, {code}, {offset}, {limit}")

    def get_relationship_catalogue(self, release, kind):
        self._record("get_relationship_catalogue", release.pinned_terminology, kind)
        rows = (
            catalogue_rows(kind, release.version, release.terminology)
            if self.catalogues is None
            else self.catalogues[kind]
        )
        verify_content(rows, release, redact=self.http._redact)
        return rows

    def get_terminologies(self, terminology=None, *, latest=False, tag=None):
        self._record("get_terminologies", terminology, (latest, tag))
        rows = self.rows
        if rows is None:
            rows = [
                terminology_row(
                    self.release.version, self.release.date, **{self.release.channel: "true"}
                )
            ]
        matching = (terminology_row_matches(row, terminology, latest, tag) for row in rows)
        return [row for row, kept in zip(rows, matching, strict=True) if kept]

    def get_concept(self, code, release, include=LOOKUP_INCLUDE):
        self._record("get_concept", release.pinned_terminology, code)
        self.includes.append(include)
        if code not in self.concepts:
            raise EVSNotFoundError(f"{code} not found")
        raw = self._concept(code, include)
        verify_content([raw], release, redact=self.http._redact)
        return raw

    def get_concepts_by_codes(self, codes, release, include=INDEX_INCLUDE):
        codes = list(codes)
        self._record("get_concepts_by_codes", release.pinned_terminology, codes)
        self.includes.append(include)
        known = [
            self._concept(code, include) for code in dict.fromkeys(codes) if code in self.concepts
        ]
        verify_content(known, release, redact=self.http._redact)
        return known[1:] + known[:1]

    def get_descendants(self, code, max_level, release):
        self._record("get_descendants", release.pinned_terminology, (code, max_level))
        return [item for item in self.descendants.get(code, []) if item["level"] <= max_level]


def code_map(identifier="123", **extra):
    return {
        "CDE Public ID": identifier,
        "Version": "2",
        "CRDC Name": "Map",
        "Used By": "CRDC, CIP, ",
        "permissibleValues": [
            {"Permissible Value": "A", "Concept Code": "C1:C2"},
            {"Permissible Value": "B", "Concept Code": None},
        ],
    } | extra


def data_element(public_id="123", **extra):
    return {
        "publicId": public_id,
        "version": "2",
        "longName": "Contract fixture",
        "context": "TEST",
        "workflowStatus": "RETIRED ARCHIVED",
        "registrationStatus": "Application",
        "dateCreated": "2020-01-01",
        "dateModified": "2026-08-25",
        **extra,
    }


def primary_element(value="To a large extent", codes=None, **fields):
    """Contract-crafted metadata, not a recording of CDE 2178439."""
    return data_element(
        fields.pop("publicId", "2178439"),
        ValueDomain={
            "PermissibleValues": [
                {
                    "publicId": "123",
                    "value": value,
                    "ValueMeaning": {
                        "publicId": "456",
                        "version": "1",
                        "longName": "Crafted value meaning",
                        "Concepts": codes
                        if codes is not None
                        else [
                            {
                                "conceptCode": "C49508",
                                "evsSource": "NCI_CONCEPT_CODE",
                                "primaryIndicator": "No",
                                "displayOrder": "1",
                            },
                            {
                                "conceptCode": "C25332",
                                "evsSource": "NCI_CONCEPT_CODE",
                                "primaryIndicator": "Yes",
                                "displayOrder": "0",
                            },
                            {
                                "conceptCode": "C65107",
                                "evsSource": "NCI_CONCEPT_CODE",
                                "primaryIndicator": "No",
                                "displayOrder": "2",
                            },
                        ],
                    },
                }
            ]
        },
        **fields,
    )


def form(**extra):
    raw = data_element()
    return (
        {k: v for k, v in raw.items() if k != "publicId"}
        | {
            "publicID": "123",
            "modules": [{"name": "Module", "questions": [{"text": "Q"}]}],
        }
        | extra
    )


def cde_row(identifier="123", **extra):
    return data_element(identifier, score=0.75, ruleDescription="Exact", matchedText="Q") | extra


def cde_response(name="Q", matches=None):
    return {"matchResults": {"entity": name, "matches": [] if matches is None else matches}}


def vm_row(**extra):
    return {
        "itemType": "Concept",
        "itemId": "123",
        "version": "2",
        "matchedName": "Value",
        "ruleDescription": "Exact",
        "concept": "C123",
        "evsSource": "NCI_CONCEPT_CODE",
        "context": "TEST",
        "workflowStatus": "RETIRED ARCHIVED",
        "registrationStatus": None,
        "crosswalkCode": "NA",
        "crosswalkDescription": "NA",
        **extra,
    }


def vm_response(name="Q", matches=None):
    return {"matchResults": [{"name": name, "matches": [] if matches is None else matches}]}


def selected_environment():
    """Independent recorded policy input shared by benchmark record and evidence contracts."""
    return {
        "name": "evs-only",
        "origins": {
            "evs": "https://example.test/api",
            "evs-fhir": "https://example.test/fhir/r4",
            "cadsr": None,
            "cadsr-ftp": None,
            "cadsr-contracts": None,
            "ssis": None,
            "ssis-sparql": None,
        },
        "policy_sha256": "a" * 64,
    }


@contextmanager
def captured():
    """Capture actual JSON records through the production formatter."""

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("nci_sip_mcp")
    level, disabled = logger.level, logging.root.manager.disable
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logging.disable(logging.NOTSET)
    try:
        yield stream
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
        logging.disable(disabled)


def records(stream, event="call_completed"):
    found = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [record for record in found if record["event"] == event]


def schema_five(conn):
    statements = (
        (
            "CREATE TABLE manifests (build_id TEXT PRIMARY KEY, payload TEXT NOT NULL, "
            "active INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'complete')"
        ),
        "CREATE UNIQUE INDEX manifests_single_active ON manifests(active) WHERE active = 1",
        (
            "CREATE TABLE concepts (build_id TEXT, code TEXT, payload TEXT, name_key TEXT, "
            "PRIMARY KEY (build_id, code))"
        ),
        "CREATE INDEX concepts_name ON concepts(build_id, name_key)",
        (
            "CREATE TABLE fields (id INTEGER PRIMARY KEY, build_id TEXT, code TEXT, "
            "kind TEXT, text TEXT, vector TEXT)"
        ),
        "CREATE INDEX fields_concept ON fields(build_id, code)",
        "CREATE TABLE vector_lsh (field_id INTEGER, table_id INTEGER, bucket INTEGER)",
        "PRAGMA user_version = 5",
    )
    for statement in statements:
        conn.execute(statement)


class NoRedirect(HTTPRedirectHandler):
    # urllib calls this by name in the independent buffered-provider double.
    def redirect_request(self, *args, **kwargs):
        return None


class BufferedPolicy:
    """An explicit local transport double for the core protocol's independent contract."""

    def __init__(self, url, *, unreadable=False, deny_wait=False):
        self.url, self.unreadable, self.deny_wait = url, unreadable, deny_wait
        self.waits = []
        self.reads = []
        self.witnesses = []

    @contextmanager
    def request(self, request):
        if request.full_url != self.url:
            raise RequestPolicyError("authorization")
        self.selected = request
        yield self

    def check_wait(self, delay_seconds):
        self.waits.append(delay_seconds)
        if self.deny_wait:
            raise RequestPolicyError("deadline")

    def exchange(self, *, timeout_seconds, response_limit, on_start):
        opener = build_opener(ProxyHandler({}), NoRedirect())
        self.witnesses.append(on_start.refused_before_entry)
        on_start()
        self.witnesses.append(on_start.refused_before_entry)
        try:
            response = opener.open(self.selected, timeout=timeout_seconds)
        except HTTPError as error:
            response = error
        with response:
            limit = 4096 if response.status >= HTTPStatus.BAD_REQUEST else response_limit + 1
            self.reads.append(limit)
            payload = response.read(limit)
            state = "unreadable" if self.unreadable else "complete"
            return Exchange(response.status, dict(response.headers), payload, state)


class LocalPolicy:
    def __init__(self):
        self.token = AccessToken(
            token="synthetic",  # noqa: S106 - local test double, not a credential
            client_id="client",
            subject="caller",
            scopes=["mcp"],
            expires_at=int(time()) + 600,
            resource="http://127.0.0.1:8000/mcp",
            claims={"iss": "https://issuer.example", "tenant": "tenant"},
        )
        self.principal = Principal("https://issuer.example", "caller", "tenant", "client")
        self.capabilities = frozenset({"get_concept"})
        self.bundle = HTTPAuthIntegration(
            AuthSettings.model_validate(
                {
                    "issuer_url": "https://issuer.example",
                    "resource_server_url": "http://127.0.0.1:8000/mcp",
                    "required_scopes": ["mcp"],
                    "validate_token_resource": True,
                }
            ),
            self,
            self.resolve,
        )

    async def verify_token(self, token):
        return self.token if token == "synthetic" else None  # noqa: S105 - test double

    async def resolve(self):
        if get_access_token() is None:
            return None
        return Authority(self.principal, self.capabilities, "v1", time() + 60)


@contextmanager
def closed_proxy_environment():
    """A child environment whose HTTP proxy never answers and has no exceptions."""

    # A bound socket that does not listen keeps its port, so nothing else can answer there.
    with socket.socket() as proxy:
        proxy.bind(("127.0.0.1", 0))
        yield {"http_proxy": f"http://127.0.0.1:{proxy.getsockname()[1]}", "no_proxy": ""}
