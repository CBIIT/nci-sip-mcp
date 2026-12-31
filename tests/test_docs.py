"""The documentation names what the code defines: settings, error codes and modules.

The tools and resources in QUICKSTART.md are compared with the running server in test_server.
"""

import asyncio
import hashlib
import importlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import get_args
from unittest.mock import patch

import yaml
from jsonschema import Draft202012Validator
from mcp.client import Client

from nci_sip_acceptance import traffic_identity as acceptance_identity
from nci_sip_mcp.admission import MAX_CONCURRENT_CALLS, MAX_TOOL_STARTS, START_WINDOW_MS
from nci_sip_mcp.api_starts import (
    MAX_API_PAUSE_SECONDS,
    MAX_CONCURRENT_API_CALLS,
    MIN_API_PAUSE_SECONDS,
)
from nci_sip_mcp.audit import (
    MAX_AUDITED_LIST_TEXT,
    MAX_AUDITED_TEXT,
    MAX_AUDITED_UNCLASSIFIED,
    Audit,
)
from nci_sip_mcp.bounds import MAX_TRAVERSAL_REQUESTS
from nci_sip_mcp.cli import build_parser
from nci_sip_mcp.config import (
    DEFAULT_CALL_DEADLINE_SECONDS,
    DEFAULT_EXCLUSION_ROLE_CODES,
    MAX_HTTP_SESSIONS_PER_PRINCIPAL,
    Settings,
)
from nci_sip_mcp.context import Context
from nci_sip_mcp.errors import CORRELATION_ID_FORM, MAX_ECHOED_NAME, ErrorCode, correlated
from nci_sip_mcp.evs import LICENSE_KEY_HEADER
from nci_sip_mcp.handlers import DEFAULT_MAPSET_PAGE_SIZE, MAX_MAPSET_PAGE_SIZE
from nci_sip_mcp.http_client import MAX_RETRY_DELAY_SECONDS
from nci_sip_mcp.models import IndexManifest
from nci_sip_mcp.registry import _JSON_LEVELS, SPECS
from nci_sip_mcp.release_archive import MAX_ARCHIVE_BYTES, MAX_MEMBER_BYTES
from nci_sip_mcp.server import MAX_RESOURCE_URI, create_mcp
from nci_sip_mcp.traffic_identity import IdentitySnapshot, installation_label, user_agent
from nci_sip_mcp.transport import (
    GRACEFUL_SHUTDOWN_SECONDS,
    MAX_INITIALIZE_BYTES,
    MAX_INITIALIZE_ENTRIES,
    MAX_REQUEST_ENTRIES,
    create_http_app,
)
from nci_sip_mcp.validation import (
    MAX_ARGUMENT_ENTRIES,
    MAX_DESCENDANT_CLOSURE_CONCEPTS,
    MAX_DICTIONARY_TEXT,
    MAX_HEADER_TEXT,
    MAX_IDENTIFIER_TEXT,
    MAX_MATCH_TEXT,
    MAX_PERMISSIBLE_VALUES_PER_ENTITY,
    MAX_QUERY_TEXT,
    MAX_QUESTION_TEXT,
    MAX_SAMPLES_PER_COLUMN,
    MAX_SEARCH_FILTER_TEXT,
    MAX_TEXT_TARGET_BYTES,
    PROFILES,
    RELEASE_CHANNELS,
    UPSTREAM_MODES,
)

ROOT = Path(__file__).parent.parent
PACKAGE = ROOT / "src" / "nci_sip_mcp"
QUICKSTART = (ROOT / "QUICKSTART.md").read_text(encoding="utf-8")
ARCHITECTURE = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")


def section(document, heading):
    """The text of a second-level section, without its heading."""

    return document.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


def bullet_names(text):
    """The name in backticks that starts each bullet of a Markdown list."""

    return re.findall(r"^- `([^`]+)`", text, flags=re.MULTILINE)


def first_column(table):
    """The names in backticks in the first column of a Markdown table."""

    rows = [row.split("|")[1] for row in table.splitlines() if re.match(r"\|\s*`", row)]
    return {name for row in rows for name in re.findall(r"`([^`]+)`", row)}


# Stands in for a result until it is captured from a live run.
RESULT_PENDING = "<!-- result: to be captured from a live run -->"
CALL = re.compile(r"^Call:\n\n```json\n(.+)\n```$", flags=re.MULTILINE)


RECORDS = yaml.safe_load((ROOT / "spec/records.yaml").read_text(encoding="utf-8"))


def provenances(value):
    """Every provenance record nested anywhere in a parsed example."""

    children = value.values() if isinstance(value, dict) else value
    nested = (
        [each for item in children for each in provenances(item)]
        if isinstance(value, dict | list)
        else []
    )
    own = [value["provenance"]] if isinstance(value, dict) and "provenance" in value else []
    return own + nested


def served_arguments():
    """The arguments each tool of the server takes, by tool."""

    async def run(data_dir):
        async with Client(create_mcp(Settings(data_dir=data_dir))) as client:
            tools = (await client.list_tools()).tools
            return {tool.name: set(tool.input_schema["properties"]) for tool in tools}

    with tempfile.TemporaryDirectory() as directory:
        return asyncio.run(run(Path(directory)))


# Build personal filenames from parts so this contract does not itself name them.
LOCAL_AGENT_FILES = tuple(
    "".join(parts)
    for parts in (
        ("CLAUDE", ".local.md"),
        (".claude", "/settings.local.json"),
        (".mcp", ".json"),
    )
)
LOCAL_AGENT_PATHS = (*LOCAL_AGENT_FILES, ".claude/worktrees/")


def tracked_mentions_of_local_agent_files(root):
    """Personal filename mentions in tracked readable files, except the ignore file.

    Untracked files and non-file entries are outside this scan; undecodable bytes are replaced.
    """

    listing = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607 - git from PATH
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    found = []
    for name in filter(None, listing.split("\0")):
        path = root / name
        if name == ".gitignore" or not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        found += [
            f"{name}:{number}"
            for number, line in enumerate(lines, 1)
            if any(local in line for local in LOCAL_AGENT_FILES)
        ]
    return found


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def tracked_documents():
    """Tracked Markdown files, except the generated specification and the upstream packages."""

    tracked = subprocess.run(
        ["git", "ls-files", "*.md"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [
        name
        for name in tracked
        if not name.startswith(("spec/", "docs/upstream/")) and name != "docs/specification.md"
    ]


def shell_lines(name):
    """(line number, text) of each line inside a shell or unlabelled fenced block."""

    fence = None
    for number, line in enumerate(read(name).splitlines(), 1):
        text = line.strip()
        if text.startswith("```"):
            fence = None if fence is not None else text[3:]
        elif fence in ("", "bash", "sh", "console"):
            yield number, text


def operations_rows(document, heading):
    """Bounded two-value contract columns; the remaining column explains their meaning."""
    text = document.partition(f"\n## {heading}\n")[2].split("\n## ", 1)[0]
    return [
        tuple(cell.strip().strip("`") for cell in line.split("|")[1:3])
        for line in text.splitlines()
        if line.startswith("| `")
    ]


def operations_endpoints(settings):
    """The installed health/readiness routes and their available/unavailable responses."""
    app = create_http_app(settings, context=Context(settings))
    endpoints = {
        route.path: route.endpoint for route in app.routes if route.path in {"/health", "/ready"}
    }
    health = asyncio.run(endpoints["/health"](None))
    ready = asyncio.run(endpoints["/ready"](None))
    required = create_http_app(replace(settings, http_require_index=True))
    blocked_endpoint = next(route.endpoint for route in required.routes if route.path == "/ready")
    with patch("nci_sip_mcp.transport.emit") as transition:
        blocked = asyncio.run(blocked_endpoint(None))
    return {
        **{
            path: [response.status_code, json.loads(response.body)]
            for path, response in (
                ("/health", health),
                ("/ready", ready),
                ("/ready:unavailable", blocked),
            )
        },
        transition.call_args.args[2]: sorted(transition.call_args.kwargs),
    }


def operations_signals(settings):
    """Resolve the document's inventory through the interfaces that own the signals."""
    with patch("nci_sip_mcp.audit.emit") as completion:
        Audit("doc-contract", {}, {}, (), result={}).finish()
    manifest = IndexManifest(
        "ncit",
        "test",
        None,
        "hashing",
        "hashing",
        0,
        "test",
        embedding_dimensions=None,
        build_id="test",
    )
    with correlated():
        manifest_fields = sorted(manifest.to_result())
    return {
        **operations_endpoints(settings),
        completion.call_args.args[2]: sorted(completion.call_args.kwargs),
        "ErrorCode": sorted(get_args(ErrorCode)),
        next(spec.uri for spec in SPECS if spec.operation == "index_resource"): manifest_fields,
    }


class FunctionalStatusDocumentationTest(unittest.TestCase):
    def test_readme_links_the_single_canonical_status_and_public_evidence(self):
        overview = section(read("README.md"), "Status")
        page = read("docs/functional-status.md")
        self.assertIn("[Functional status](docs/functional-status.md)", overview)
        self.assertNotIn("<!-- acceptance-status:", read("README.md"))
        self.assertEqual(page.count("<!-- acceptance-status:begin -->"), 1)
        self.assertEqual(page.count("<!-- acceptance-status:end -->"), 1)
        self.assertIn("(evidence/acceptance-fixture/2026-11-12.json)", page)
        self.assertIn("(evidence/acceptance-fixture/2026-11-12.yaml)", page)
        self.assertIn("(evidence/functional-status/2026-11-12.yaml)", page)

    def test_current_access_policy_is_separate_from_the_dated_checkpoint(self):
        page = read("docs/functional-status.md")
        paragraphs = page.split("\n\n")
        current = next((p for p in paragraphs if p.startswith("**Current access policy")), "")
        text = " ".join(current.split())
        for statement in (
            "not part of the 12 November checkpoint",
            "No caDSR service is prohibited",
            "larger tests are announced",
            "request count",
            "no Cartesian products",
            "[scheduled live suite](../acceptance/README.md) still holds caDSR cases",
            "QUICKSTART.md#upstream-access-and-ssis-transition",
        ):
            with self.subTest(statement=statement):
                self.assertIn(statement, text)
        self.assertIn("grants no permission", text)
        for stale in ("have not been issued", "traffic is prohibited"):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, text)
        self.assertIn("**Evidence checkpoint: 12 November 2026.**", page)
        self.assertIn("The cause and issuing layer of the 403 are unknown.", page)
        history = next((p for p in paragraphs if p.startswith("**November staging probes.")), "")
        self.assertIn("24 November", history)
        self.assertIn("7139797516", history)
        self.assertIn("cause not inferred", history)

    def test_contact_tables_say_what_the_checkpoint_evidence_records_not_what_never_happened(self):
        services = section(
            read("docs/functional-status.md"), "Services, environments and destinations"
        )
        self.assertIn("not a report on the current release", services)
        self.assertIn("no later request recorded in this checkpoint's evidence", services)
        self.assertNotIn("current traffic paused", services)

    def test_fixture_readme_separates_the_october_history_from_the_current_credential_status(self):
        text = " ".join(read("acceptance/fixtures/README.md").split())
        self.assertIn("History: the owner's decision of 3 October 2026 established", text)
        self.assertIn(
            "On 10 December 2026, the credential then reactivated for staging worked over the NIH "
            "VPN: MCP `match_data_elements` returned three matches, and a direct "
            "`GET /rad/NCILovAPI/1.0/api/v1/context_names` returned 54 names "
            "([#383](https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7598102512)). "
            "The MCP `list_contexts` call still used the legacy route and returned 404. "
            "On 28 December 2026, `list_contexts` with a newly issued credential returned 54 "
            "contexts from production.",
            text,
        )
        self.assertIn("The credentialed scenario remains contract-crafted and runs offline.", text)

    def test_cadsr_access_entry_asks_for_restored_or_verified_access(self):
        catalogue = yaml.safe_load((ROOT / "docs/upstream/catalogue.yaml").read_text())
        entry = next(e for e in catalogue["entries"] if e["id"] == "cadsr-access")
        self.assertIn("newly issued credential returned 54 contexts", entry["observation"])
        self.assertIn("24 November 2026", entry["observation"])
        self.assertIn(
            "https://github.com/CBIIT/nci-sip-mcp/issues/383#issuecomment-7139797516",
            entry["observation"],
        )
        self.assertNotIn("No credentials have been issued", entry["observation"])
        self.assertTrue(entry["expected"].startswith("Restore or verify authorized access"))

    def test_dated_fixture_provenance_matches_original_report_bytes_and_results(self):
        directory = ROOT / "docs/evidence/acceptance-fixture"
        record = yaml.safe_load((directory / "2026-11-12.yaml").read_text())
        raw = (directory / record["report"]).read_bytes()
        report = json.loads(raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), record["sha256"])
        self.assertEqual(len(raw), record["bytes"])
        self.assertEqual(record["source_sha"], "52521535f34c28288b3b6615d0bea33548f8af88")
        self.assertEqual((record["run"], record["artifact"]), (43244797057, 13955734610))
        self.assertEqual((report["mode"], report["transport"]), ("fixture", "stdio"))
        self.assertEqual(report["suite"], record["suite_original"])
        self.assertEqual(report["run"], record["run_original"])
        self.assertEqual(
            report["run"],
            {"exit_status": 0, "selected": 1005, "finished": 1005, "worker_crashes": 0},
        )
        self.assertEqual(
            Counter(row["outcome"] for row in report["tests"].values()), {"passed": 1005}
        )
        self.assertEqual(record["outcomes"], {"passed": 1005})
        self.assertEqual(len(report["tests"]), 1005)
        self.assertEqual(report["failed_gates"], [])
        self.assertEqual(report["unrun_gates"], [])
        self.assertFalse(any(row["unmatched"] for row in report["tests"].values()))

    def test_public_discovery_record_preserves_failed_and_unexecuted_results(self):
        record = yaml.safe_load(
            (ROOT / "docs/evidence/functional-status/2026-11-12.yaml").read_text()
        )
        self.assertEqual(
            set(record),
            {
                "kind",
                "environment",
                "source_sha",
                "date",
                "destination",
                "method",
                "target",
                "started",
                "finished",
                "command_elapsed_seconds",
                "command_exit_code",
                "status",
                "content_type",
                "body_bytes",
                "private_body_sha256",
                "failure",
                "logical_requests",
                "attempts",
                "transport_entries",
                "active",
                "pending_receipts",
                "admission",
                "summary_state",
                "observation_complete",
                "release_selected",
                "MCP_concept_observation",
                "new_native_suite_runs",
                "UAT_runs",
                "repeats",
                "first_result",
                "reviewer_disposition",
                "next_owner",
            },
        )
        self.assertEqual(record["destination"], "https://api-evsrest.nci.nih.gov:443")
        self.assertEqual(
            record["target"],
            "/api/v1/metadata/terminologies?terminology=ncit&latest=true&tag=monthly",
        )
        self.assertEqual(
            (record["status"], record["content_type"], record["body_bytes"]),
            (403, "text/html", 118),
        )
        self.assertEqual(
            record["private_body_sha256"],
            "58bf2215b395dcac74c009aa98701854e43cbe54a1cd3a95fee6a647ca9910d4",
        )
        self.assertEqual(
            (record["logical_requests"], record["attempts"], record["transport_entries"]), (1, 1, 1)
        )
        self.assertEqual((record["active"], record["pending_receipts"]), (0, 0))
        self.assertEqual((record["admission"], record["summary_state"]), ("closed", "failed"))
        self.assertEqual(record["MCP_concept_observation"], "unexecuted: blocked by discovery")
        self.assertEqual(
            (record["new_native_suite_runs"], record["UAT_runs"], record["repeats"]), (0, 0, 0)
        )
        self.assertIs(record["release_selected"], False)
        self.assertIs(record["observation_complete"], True)


class OperationsDocumentationTest(unittest.TestCase):
    def assert_signals(self, document, available):
        rows = operations_rows(document, "Available signals")
        self.assertEqual(len(rows), 7, "operations signal inventory must describe seven interfaces")
        self.assertEqual({name for name, _ in rows}, set(available))
        for name, encoded in rows:
            self.assertIn(name, available)
            if name == "ErrorCode":
                self.assertLessEqual(set(json.loads(encoded)), set(available[name]))
            else:
                self.assertEqual(json.loads(encoded), available[name])

    def assert_settings(self, document):
        rows = operations_rows(document, "Operational settings")
        self.assertGreater(len(rows), 0, "operations settings inventory must not be empty")
        self.assertEqual({name for name, _ in rows}, set(re.findall(r"NCI_SIP_[A-Z_]+", document)))
        with patch.dict(os.environ, clear=True):
            defaults = Settings.from_env()
        for name, encoded in rows:
            attribute = name.removeprefix("NCI_SIP_").lower()
            self.assertTrue(hasattr(defaults, attribute), name)
            self.assertEqual(json.loads(encoded), getattr(defaults, attribute), name)

    def test_governance_has_one_owner_for_the_sponsor_approval_path(self):
        expected = (
            "The government sponsor approves changes; the NCI SIP MCP project coordinator "
            "relays that approval."
        )
        for name, owner in (("docs/process.md", True), ("CONTRIBUTING.md", False)):
            paragraphs = [" ".join(p.split()) for p in read(name).split("\n\n")]
            found = [p for p in paragraphs if p.startswith("The government sponsor")]
            self.assertEqual(found, [expected] if owner else [], name)
        delivery = read("CONTRIBUTING.md").partition("## Pull requests and releases\n")[2]
        self.assertIn(
            "Follow the [project work process](docs/process.md#how-work-is-done)",
            delivery.split("\n### ", 1)[0],
        )

    def test_operations_signals_and_settings_match_their_runtime_owners(self):
        path = ROOT / "docs/operations.md"
        document = path.read_text() if path.exists() else ""
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("nci_sip_mcp.server.configure_logging"),
        ):
            available = operations_signals(Settings(data_dir=Path(directory)))
        self.assert_signals(document, available)
        self.assert_settings(document)

    def test_invented_operations_claims_fail_the_same_document_comparisons(self):
        document = read("docs/operations.md")
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("nci_sip_mcp.server.configure_logging"),
        ):
            available = operations_signals(Settings(data_dir=Path(directory)))
        mutations = (
            ("/ready`", "/invented`", self.assert_signals),
            ("elapsedMs", "inventedField", self.assert_signals),
            ("builtAt", "inventedDate", self.assert_signals),
            ("NCI_SIP_LOG_LEVEL", "NCI_SIP_INVENTED", self.assert_settings),
            ('`"INFO"`', '`"DEBUG"`', self.assert_settings),
            (
                "## Operational settings",
                "NCI_SIP_UNLISTED\n\n## Operational settings",
                self.assert_settings,
            ),
        )
        for old, new, compare in mutations:
            with self.subTest(old=old):
                self.assertIn(old, document)
                arguments = (available,) if compare == self.assert_signals else ()
                with self.assertRaises(AssertionError):
                    compare(document.replace(old, new), *arguments)


class DocumentationTest(unittest.TestCase):
    def test_ruff_lint_ignores_are_limited_to_the_declared_scopes(self):
        config = tomllib.loads((ROOT / "pyproject.toml").read_text())
        per_file = config["tool"]["ruff"]["lint"]["per-file-ignores"]
        self.assertEqual(
            per_file,
            {
                "!src/**": ["TID253"],
                "src/nci_sip_mcp/{context,index_adapter,index_errors,indexing}.py": ["TID251"],
                "src/nci_sip_mcp/seam.py": ["N803"],
                "src/nci_sip_mcp/content.py": ["N803"],
                "src/nci_sip_mcp/cadsr_matching.py": ["N803"],
                "src/nci_sip_mcp/workflows.py": ["N803"],
                "src/nci_sip_mcp/cadsr_content.py": ["N803"],
                "src/nci_sip_mcp/server.py": ["PLC0415"],
                "src/nci_sip_mcp/transport.py": ["PLC0415"],
                "scripts/**/*.py": ["T20"],
                "acceptance/{tests,selftests}/**/*.py": ["S101"],
            },
        )
        lint = config["tool"]["ruff"]["lint"]
        self.assertEqual(
            set(lint),
            {
                "select",
                "extend-select",
                "ignore",
                "per-file-ignores",
                "external",
                "flake8-tidy-imports",
            },
        )
        self.assertEqual(lint["ignore"], ["PLR0913", "PLR0917", "TC001", "TC002", "TC003"])
        self.assertEqual(lint["external"], ["V105", "V107"])

    def test_ruff_enforces_effective_parameter_spelling_outside_spec_modules(self):
        paths = [
            ("src/nci_sip_mcp/seam.py", 0),
            ("src/nci_sip_mcp/content.py", 0),
            ("src/nci_sip_mcp/cadsr_matching.py", 0),
            ("src/nci_sip_mcp/workflows.py", 0),
            ("src/nci_sip_mcp/cadsr_content.py", 0),
            ("src/nci_sip_mcp/config.py", 1),
        ]
        for name, exit_code in paths:
            with self.subTest(path=name):
                result = subprocess.run(  # noqa: S603 - real project Ruff configuration.
                    [
                        sys.executable,
                        "-m",
                        "ruff",
                        "check",
                        "--no-cache",
                        "--output-format",
                        "json",
                        "--stdin-filename",
                        name,
                        "-",
                    ],
                    cwd=ROOT,
                    input="def public(camelCase):\n    return camelCase\n",
                    capture_output=True,
                    text=True,
                    check=False,
                )
                diagnostic = {
                    "cell": None,
                    "code": "N803",
                    "end_location": {"column": 21, "row": 1},
                    "filename": str(ROOT / name),
                    "fix": None,
                    "location": {"column": 12, "row": 1},
                    "message": "Argument name `camelCase` should be lowercase",
                    "name": "invalid-argument-name",
                    "noqa_row": 1,
                    "severity": "error",
                    "url": "https://docs.astral.sh/ruff/rules/invalid-argument-name",
                }
                self.assertEqual(result.returncode, exit_code)
                self.assertEqual(result.stderr, "")
                self.assertEqual(json.loads(result.stdout), [diagnostic] if exit_code else [])

    def test_effective_git_attributes_preserve_text_fonts_and_generated_documents(self):
        attributes = ["text", "eol", "binary", "diff", "merge", "linguist-generated"]
        paths = [
            "README.md",
            "docs/site-assets/fonts/open-sans.ttf",
            "docs/specification.md",
            "docs/behavioural-tests.md",
            "docs/threat-model.md",
        ]
        result = subprocess.run(  # noqa: S603 - Git is the effective attribute boundary.
            ["git", "check-attr", "-z", *attributes, "--", *paths],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        text = ["auto", "lf", "unspecified", "unspecified", "unspecified", "unspecified"]
        generated = ["auto", "lf", "unspecified", "unspecified", "unspecified", "set"]
        font = ["unset", "lf", "set", "unset", "unset", "unspecified"]
        expected = [
            value
            for path, values in zip(paths, [text, font, generated, generated, text], strict=True)
            for attribute, setting in zip(attributes, values, strict=True)
            for value in (path, attribute, setting)
        ]
        self.assertEqual(result.stdout.split("\0")[:-1], expected)

    def test_typing_conventions_are_consulted_before_python_and_in_type_review(self):
        process = " ".join(read("docs/process.md").split())
        self.assertIn(
            "Before changing Python, read CONTRIBUTING.md's Typing conventions.",
            process,
        )
        self.assertIn(
            "In the type review, check the diff against the Typing conventions in CONTRIBUTING.md.",
            process,
        )
        conventions = (
            read("CONTRIBUTING.md").partition("### Typing conventions\n")[2].split("\n## ", 1)[0]
        )
        rows = [line.split("|")[1:3] for line in conventions.splitlines() if line.startswith("| ")][
            2:
        ]
        self.assertEqual(
            [(status.strip(), situation.strip()) for status, situation in rows],
            [
                ("Standard", "MCP inputs"),
                ("Project convention", "MCP output"),
                ("Standard", "Trust boundaries"),
                ("Project convention", "Internal data"),
                ("Standard", "JSON records"),
                ("Standard", "Interfaces"),
                ("Project convention", "Closed sets"),
                ("Standard", "Distinct identifiers"),
                ("Project convention", "Storage"),
                ("Project convention", "Escapes"),
            ],
        )

    def test_domain_stories_name_the_specification_prompts_and_exact_tool_sequences(self):
        path = ROOT / "docs/user-acceptance.md"
        document = path.read_text(encoding="utf-8") if path.exists() else ""
        prompts = yaml.safe_load(read("spec/prompts.yaml"))
        stories = re.findall(r"^## Story: `([^`]+)`\n(.*?)(?=\n## |\Z)", document, re.M | re.S)

        self.assertEqual({name for name, _ in stories}, set(prompts))
        for name, story in stories:
            with self.subTest(name):
                tools = re.search(r"^Tools: (.+)$", story, re.M).group(1)
                self.assertEqual(re.findall(r"`([^`]+)`", tools), prompts[name]["tools"])
                prompt = re.search(r"^Prompt: (.+)$", story, re.M).group(1)
                self.assertEqual(
                    re.findall(r"`([^`]+)`", prompt),
                    [name, *[argument["name"] for argument in prompts[name]["arguments"]]],
                )
                for label in (
                    "Role",
                    "Need",
                    "Benefit",
                    "Given",
                    "When",
                    "Then",
                    "Pass criteria",
                    "Role confirms",
                    "Gaps",
                    "Evidence",
                ):
                    self.assertRegex(story, rf"(?m)^{label}: .+\S")

    def test_uat_records_provider_approval_and_configuration_without_claiming_execution(self):
        document = read("docs/user-acceptance.md")
        for statement in (
            (
                "Status: first participant judgment recorded; "
                "the four planned UAT journeys have not run."
            ),
            (
                "Owner clarification, 25 October 2026: NCI/NIH approves model providers. "
                "Any MCP-capable client\n"
                "using an NCI-approved model provider is a valid UAT environment."
            ),
            "Decision owner: NCI model-provider/platform owner.",
            (
                "Known examples include Claude Code (desktop), ChatGPT (Codex) and GitHub Copilot, "
                "which can\n"
                "host a local stdio MCP server, and access to AWS Bedrock models through Cloud "
                "One. "
                "These are\n"
                "examples, not a closed list. Bedrock through Cloud One is a model source, "
                "not an MCP client;\n"
                "record the client separately from its provider and model."
            ),
            (
                "Before each session, confirm and record that the model provider is NCI-approved, "
                "the model\n"
                "name and version, the client name and version, and the transport. "
                "An unapproved provider is\n"
                "not a valid UAT environment; missing confirmation or configuration details "
                "block the session."
            ),
            (
                "A story is accepted only for the client, provider and model configuration "
                "in its recorded run,\n"
                "including the client and model versions. Results do not establish acceptance "
                "for another\n"
                "client, provider or model configuration."
            ),
            (
                "Keep one record per story, client/provider/model configuration, participant "
                "and attempt, with\n"
                "references to the retained artifacts:"
            ),
            (
                "- `environment`: client name and version, model name and version, "
                "model provider and NCI\n"
                "  provider approval reference, model source (such as Bedrock via Cloud One), "
                "transport, profile,\n"
                "  server version and commit SHA."
            ),
        ):
            self.assertIn(statement, document)
        self.assertNotRegex(document, r"(?i)permission|approved\s+client")
        self.assertEqual(
            bullet_names(section(document, "Evidence record")),
            [
                "story",
                "participant",
                "environment",
                "content",
                "conversation",
                "trace",
                "decision",
            ],
        )

    def test_readme_explains_client_orchestration_and_links_the_uat_plan(self):
        readme = read("README.md")
        for statement in (
            "The client model holds the conversation and selects tool calls; the prompts guide it.",
            "The tools are deterministic; the server runs no LLM.",
            (
                "Workflow tools also bundle their own upstream calls deterministically, "
                "with provenance."
            ),
            "[Domain-user stories and UAT plan](docs/user-acceptance.md)",
            "UAT runs in any MCP-capable client that uses an NCI-approved model provider.",
            (
                "The first participant rated the API-equivalence task usable; "
                "the four planned journeys have not run."
            ),
        ):
            self.assertIn(statement, readme)

    def test_quickstart_introduces_exactly_the_settings_the_code_reads(self):
        setting = re.compile(r"NCI_SIP_[A-Z_]+")
        sources = [path.read_text(encoding="utf-8") for path in PACKAGE.glob("*.py")]
        read_by_the_code = {name for source in sources for name in setting.findall(source)}

        # A setting is introduced by its row in the table or by an `export` example.
        exported = set(re.findall(r"^export (NCI_SIP_[A-Z_]+)=", QUICKSTART, flags=re.MULTILINE))
        table = first_column(section(QUICKSTART, "Settings"))
        self.assertEqual(table | exported, read_by_the_code)
        self.assertEqual(set(setting.findall(QUICKSTART)), read_by_the_code)

    def test_quickstart_names_the_licence_key_header_and_the_wait_cap_the_client_uses(self):
        table = section(QUICKSTART, "Settings")
        row = next(
            line for line in table.splitlines() if line.startswith("| `NCI_SIP_EVS_LICENSE_KEY` |")
        )
        backoff = next(line for line in table.splitlines() if "RETRY_BACKOFF" in line)

        self.assertIn("`X-EVSRESTAPI-License-Key`", row)
        self.assertEqual(LICENSE_KEY_HEADER, "X-EVSRESTAPI-License-Key")
        self.assertIn(f"capped at {MAX_RETRY_DELAY_SECONDS:.0f} seconds", backoff)

    def test_quickstart_states_the_default_of_each_setting_in_the_table(self):
        table = section(QUICKSTART, "Settings")
        row = re.compile(r"^\|\s*`(\w+)`\s*\|\s*(`[^`]+`|unset)\s*\|", flags=re.MULTILINE)
        documented = dict(row.findall(table))
        with patch.dict(os.environ, clear=True):
            defaults = Settings.from_env()

        self.assertEqual(set(documented), first_column(table))
        for name, default in documented.items():
            with self.subTest(name):
                actual = getattr(defaults, name.removeprefix("NCI_SIP_").lower())
                if default == "unset":
                    self.assertIsNone(actual)
                elif isinstance(actual, tuple):
                    self.assertEqual(default.strip("`"), ",".join(actual))
                elif isinstance(actual, bool):
                    self.assertEqual(default.strip("`"), str(int(actual)))
                else:
                    self.assertEqual(type(actual)(default.strip("`")), actual)

    def test_quickstart_documents_the_closed_value_sets_of_the_code(self):
        table = section(QUICKSTART, "Settings")
        for variable, values in (
            ("NCI_SIP_PROFILE", PROFILES),
            ("NCI_SIP_UPSTREAM_MODE", UPSTREAM_MODES),
            ("NCI_SIP_RELEASE_CHANNEL", RELEASE_CHANNELS),
        ):
            with self.subTest(variable):
                row = next(line for line in table.splitlines() if f"`{variable}`" in line)
                purpose = row.split("|")[3]
                self.assertEqual(set(re.findall(r"`(\w+)`", purpose)), values)

    def test_quickstart_limits_table_values_match_their_code_constants(self):
        table = section(QUICKSTART, "Limits and reasons")
        rows = [line.split("|")[1:-1] for line in table.splitlines() if line.startswith("| ")]
        documented = {name.strip(): value.strip() for name, value, _reason in rows[1:]}
        expected = {
            "Outbound starts per API group": "Configured share per sliding second",
            "Concurrent calls per API group": str(MAX_CONCURRENT_API_CALLS),
            "API overload pause": (
                f"{MIN_API_PAUSE_SECONDS:g} s minimum, "
                f"{MAX_API_PAUSE_SECONDS:g} s maximum per response"
            ),
            "Open sessions per verified principal": (
                f"{MAX_HTTP_SESSIONS_PER_PRINCIPAL} per server"
            ),
            "Call deadline (`NCI_SIP_CALL_DEADLINE_SECONDS`)": (
                f"{DEFAULT_CALL_DEADLINE_SECONDS:g} s default"
            ),
            "Outbound attempts per tool call": str(MAX_TRAVERSAL_REQUESTS),
            "Tool starts per process": f"{MAX_TOOL_STARTS} per sliding {START_WINDOW_MS:,} ms",
            "Concurrent MCP tools and resource reads per process": str(MAX_CONCURRENT_CALLS),
            "HTTP shutdown drain": f"{GRACEFUL_SHUTDOWN_SECONDS:g} s",
            "`search_concepts.query`": f"{MAX_QUERY_TEXT:,}",
            "`search_concepts.property`, `propertyValue`, `subset`": (
                f"{MAX_SEARCH_FILTER_TEXT:,} each"
            ),
            "`list_mapset_entries.limit`": (
                f"{DEFAULT_MAPSET_PAGE_SIZE} default, {MAX_MAPSET_PAGE_SIZE} maximum"
            ),
            "`get_data_element.questionText`": f"{MAX_QUESTION_TEXT:,}",
            "`ground_value.text`; CDE-match `entities[].name`, `userTip`, `permissibleValues[]`; "
            "`match_value_meanings.values[]`": f"{MAX_MATCH_TEXT:,} each",
            "Dictionary `columns[].name`, `description`, `sampleValues[]`": (
                f"{MAX_DICTIONARY_TEXT:,} each"
            ),
            "`harmonize_data_dictionary.columns[].sampleValues`": (
                f"{MAX_SAMPLES_PER_COLUMN} per column"
            ),
            "`match_data_elements.entities[].permissibleValues`": (
                f"{MAX_PERMISSIBLE_VALUES_PER_ENTITY} per entity"
            ),
            "URL-carried free text: complete encoded request target, including filters/pins": (
                f"{MAX_TEXT_TARGET_BYTES:,} bytes"
            ),
            "Local lexical FTS expression": "First 64 tokens, in order",
            "`find_data_elements_for_concept` descendant closure": (
                f"{MAX_DESCENDANT_CLOSURE_CONCEPTS:,} distinct concepts, start included"
            ),
            "Plain argument text in an audit record": f"{MAX_AUDITED_TEXT} Unicode code points",
            "Unclassified arguments with an audit entry of their own, per call": str(
                MAX_AUDITED_UNCLASSIFIED
            ),
            "Entries of any one list or object in tool arguments": f"{MAX_ARGUMENT_ENTRIES:,}",
            "`index-build` release archive (`MAX_ARCHIVE_BYTES`)": (
                f"{MAX_ARCHIVE_BYTES // 2**20} MiB"
            ),
            "`index-build` archive member (`MAX_MEMBER_BYTES`)": f"{MAX_MEMBER_BYTES // 2**30} GiB",
            "Nesting of a JSON argument on the command line": f"{_JSON_LEVELS} levels",
            "Codes, ids, releases, versions and terminologies in tool arguments": (
                f"{MAX_IDENTIFIER_TEXT} Unicode code points"
            ),
            "Name repeated in a refusal": f"{MAX_ECHOED_NAME} characters, then `…`",
            "Resource URI": f"{MAX_RESOURCE_URI:,} characters",
            "One caDSR match header (a filter, or all of `terminologyScope` joined)": (
                f"{MAX_HEADER_TEXT:,} characters"
            ),
            "Entries in any one HTTP request": f"{MAX_REQUEST_ENTRIES:,}",
            "HTTP `initialize` request, stateful sessions": f"{MAX_INITIALIZE_BYTES:,} bytes",
            "Entries in an HTTP `initialize` request, stateful sessions": str(
                MAX_INITIALIZE_ENTRIES
            ),
            "Plain argument list in an audit record": f"{MAX_AUDITED_LIST_TEXT:,} characters",
            "Supplied `_meta.correlationId`": f"Full match `{CORRELATION_ID_FORM}`",
        }
        self.assertEqual(documented, expected)
        self.assertEqual(len(rows) - 1, len(expected))

    def test_quickstart_error_table_lists_exactly_the_error_codes(self):
        self.assertEqual(first_column(section(QUICKSTART, "Errors")), set(get_args(ErrorCode)))

    def test_quickstart_input_and_deadline_errors_explain_the_callers_remedy(self):
        rows = {
            cells[0].strip().strip("`"): tuple(cell.strip() for cell in cells[1:])
            for line in section(QUICKSTART, "Errors").splitlines()
            if line.startswith("| `")
            for cells in [line.split("|")[1:-1]]
        }
        meaning, details = rows["invalid_request"]
        self.assertEqual(details, "`parameter`, `reason`")
        for clause in (
            (
                "Text exceeding its field's `maxLength` or the 7,000-byte encoded URL-target "
                "ceiling is refused, never shortened: reduce the named field and check "
                "filters/pins."
            ),
            (
                "A supplied `_meta.correlationId` must fully match `[A-Za-z0-9._:-]{1,128}`: "
                "correct it or omit it; refusal uses a fresh safe ID without echoing the rejected "
                "value."
            ),
        ):
            self.assertIn(clause, meaning)
        self.assertIn(
            "Call deadline exhaustion uses this code, with `attempts` counting all outbound "
            "requests actually started across the call, including retries and release discovery",
            rows["upstream_unavailable"][0],
        )
        self.assertEqual(
            rows["timeout"][0],
            "Every attempt at an upstream request timed out (`NCI_SIP_TIMEOUT_SECONDS`; "
            "`NCI_SIP_MATCH_TIMEOUT_SECONDS` for caDSR matching) before the call deadline; "
            "timeouts are errors, never empty results",
        )

    @patch("nci_sip_mcp.server.configure_logging")
    def test_every_usage_example_calls_a_tool_and_arguments_the_server_has(self, _):
        # Creating a server installs a root log handler; take it out again.
        root = logging.getLogger()
        self.addCleanup(setattr, root, "handlers", root.handlers[:])
        self.addCleanup(root.setLevel, root.level)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        examples = section(QUICKSTART, "Usage examples").split("\n### ")[1:]
        served = served_arguments()

        self.assertEqual(len(examples), 3)
        for example in examples:
            with self.subTest(example.splitlines()[0]):
                self.assertIn('User prompt: "', example)
                # The result is still pending, or captured as a code block.
                result = example.partition("\nResult:\n\n")[2]
                self.assertTrue(result.startswith((RESULT_PENDING, "```")), result)
                call = json.loads(CALL.search(example).group(1))
                self.assertIn(call["tool"], served)
                self.assertLessEqual(set(call["arguments"]), served[call["tool"]])

    @patch("nci_sip_mcp.server.configure_logging")
    def test_selection_examples_have_effective_controls_and_validate_as_complete_calls(self, _):
        async def schemas(data_dir):
            async with Client(create_mcp(Settings(data_dir=data_dir))) as client:
                return {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}

        root = logging.getLogger()
        self.addCleanup(setattr, root, "handlers", root.handlers[:])
        self.addCleanup(root.setLevel, root.level)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        with tempfile.TemporaryDirectory() as directory:
            served = asyncio.run(schemas(Path(directory)))
        guidance = QUICKSTART.split("### Select result sections and pages\n", 1)[1].split(
            "\n### ", 1
        )[0]
        table = [line.split("|") for line in guidance.splitlines() if line.startswith("|")]
        rows = []
        for cells in table[2:]:
            self.assertEqual(len(cells), 5, cells)
            rows.append((cells[2].strip().strip("`"), cells[3].strip().strip("`")))
        expected_controls = {
            "get_concept": {"include": ["definitions"]},
            "get_data_element": {"include": ["permissibleValues", "valueDomain"]},
            "get_form": {"includeModules": False},
            "search_concepts": {"limit": 5},
            "find_data_elements_for_concept": {"includePermissibleValues": True},
            "get_code_map": {"limit": 5},
            "list_mapset_entries": {"mapsetCode": "NCIt_to_ChEBI_Mapping", "limit": 5},
            "expand_value_set": {"count": 5, "offset": 0},
        }
        self.assertEqual(sorted(name for name, _ in rows), sorted(expected_controls))
        for name, encoded in rows:
            with self.subTest(tool=name):
                arguments = json.loads(encoded)
                Draft202012Validator(served[name]).validate(arguments)
                self.assertEqual(
                    {key: arguments[key] for key in expected_controls[name]},
                    expected_controls[name],
                )

    def test_access_notices_precede_setup_and_link_the_single_usage_owner(self):
        owner = "## Upstream access and SSIS transition\n"
        self.assertEqual(QUICKSTART.count(owner), 1)
        self.assertLess(QUICKSTART.index(owner), QUICKSTART.index("\n## Install\n"))
        notice = "> **Current upstream access limits:**"
        for filename, setup, target in (
            ("README.md", "\n## Try it\n", "QUICKSTART.md"),
            ("docs/local-guide.md", "```bash", "../QUICKSTART.md"),
        ):
            with self.subTest(document=filename):
                document = read(filename)
                self.assertEqual(document.count(notice), 1)
                position = document.index(notice)
                self.assertLess(position, document.index(setup))
                block = document[position:].split("\n\n", 1)[0]
                self.assertIn(f"]({target}#upstream-access-and-ssis-transition)", block)

    def test_quickstart_access_section_states_the_current_policy(self):
        text = " ".join(section(QUICKSTART, "Upstream access and SSIS transition").split())
        for statement in (
            "**Operational status: 2026-11-24.**",
            "No caDSR service is prohibited",
            "not unrestricted permission",
            "Small spot tests are permitted",
            "larger tests are announced to the team first",
            "request count before any larger automated run",
            "SSIS queries stay bounded, with no Cartesian products",
            "NIH VPN",
            "run policy",
            "Acceptance(live) stays disabled",
            "The credential issued to this project works with production, the default endpoint.",
            "the staging v1 context-names endpoint with the credential then reactivated",
            "`/NCILovAPI/1.0/api/v1/context_names` on both staging and production.",
        ):
            with self.subTest(statement=statement):
                self.assertIn(statement, text)
        for stale in (
            "requests are prohibited",
            "traffic is paused",
            "has not issued",
            "no new stage or AI requests are authorized",
        ):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, text)

    def test_quickstart_provenance_table_names_the_fields_of_the_specification(self):
        text = section(QUICKSTART, "Provenance and truncation")

        self.assertEqual(first_column(text), set(RECORDS["provenance"]["fields"]))
        # The bounds the text lists are values of the truncation record.
        listed = re.search(r"`bound` \(([^)]*)\)", text).group(1)
        self.assertLessEqual(
            set(re.findall(r"`(\w+)`", listed)),
            set(RECORDS["truncation"]["fields"]["bound"]["values"]),
        )

    def test_quickstart_names_the_exclusion_roles_and_the_cli_flag_the_code_has(self):
        text = section(QUICKSTART, "Provenance and truncation")
        low, high = map(int, re.search(r"R(\d+) to R(\d+)", text).groups())

        self.assertEqual(
            set(DEFAULT_EXCLUSION_ROLE_CODES), {f"R{number}" for number in range(low, high + 1)}
        )
        self.assertIn("--include-raw", QUICKSTART)
        for command in ("search", "lookup"):
            arguments = build_parser().parse_args([command, "x", "--include-raw"])
            self.assertTrue(arguments.include_raw)
        # Setup also documents uv/PDM flags; its exact commands belong to the Local run
        # contracts. Check the server's runtime guidance against the actual server CLI.
        runtime_guide = QUICKSTART.split("\n## Connect a client\n", 1)[1]
        (subcommands,) = build_parser()._subparsers._group_actions
        flags = {
            flag
            for parser in subcommands.choices.values()
            for flag in parser._option_string_actions
        }
        self.assertLessEqual(set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]+", runtime_guide)), flags)

    def test_quickstart_cli_section_names_subcommands_the_cli_has(self):
        (subcommands,) = build_parser()._subparsers._group_actions
        cli = section(QUICKSTART, "MCP Tools").split("\n### CLI\n", 1)[1].split("\n### ", 1)[0]
        named = set(re.findall(r"`([a-z][a-z-]+)[ `]", cli))
        # `serve` has its own section; the three local-index commands are the diagnostics the
        # section's opening sentence names as such.
        documented_elsewhere = {"serve", "search", "lookup", "traverse"}

        self.assertTrue(named)
        self.assertLessEqual(named, set(subcommands.choices))
        self.assertEqual(set(subcommands.choices) - documented_elsewhere - named, set())

    def test_quickstart_examples_parse_and_carry_the_provenance_field_set(self):
        blocks = re.findall(r"```json\n(.*?)\n```", QUICKSTART, flags=re.DOTALL)
        found = [record for block in blocks for record in provenances(json.loads(block))]
        fields = RECORDS["provenance"]["fields"]
        required = {name for name, spec in fields.items() if not spec.get("optional")}
        required -= {"graphs"}
        allowed = set(fields) | set(RECORDS["traversal"]["fields"])

        # One lookup, one hit, and in the shortened neighborhood two nodes plus one edge.
        self.assertEqual(len(found), 5)
        for record in found:
            self.assertLessEqual(required, set(record))
            self.assertLessEqual(set(record), allowed)

    def test_architecture_provenance_section_names_functions_that_exist(self):
        # `owner.name`, where the owner is a module or a class of one; `models.py` is a file name.
        named = re.findall(r"`(\w+)\.(?!py\b)(\w+)`", section(ARCHITECTURE, "Provenance"))
        stems = sorted(path.stem for path in PACKAGE.glob("*.py") if path.stem != "__init__")
        modules = {stem: importlib.import_module(f"nci_sip_mcp.{stem}") for stem in stems}
        owners = dict(modules)
        for module in modules.values():
            owners.update(vars(module))

        self.assertTrue(named)
        for owner, name in named:
            with self.subTest(f"{owner}.{name}"):
                self.assertTrue(hasattr(owners[owner], name))

    def test_architecture_describes_every_module(self):
        modules = {path.name for path in PACKAGE.glob("*.py")} - {"__init__.py"}

        self.assertEqual(first_column(section(ARCHITECTURE, "Components")), modules)

    def test_agent_instructions_exist_and_no_tracked_file_names_a_local_tool_file(self):
        self.assertTrue((ROOT / "AGENTS.md").is_file(), "AGENTS.md must exist")
        mentions = tracked_mentions_of_local_agent_files(ROOT)

        self.assertEqual(
            mentions,
            [],
            "only .gitignore may name the local files of a coding tool "
            f"({', '.join(LOCAL_AGENT_FILES)}); found at {', '.join(mentions)}",
        )

    def test_shared_agent_files_are_tracked_and_the_entry_file_only_imports_the_rules(self):
        tracked = subprocess.run(
            ["git", "ls-files", "-z"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\0")

        self.assertEqual(
            {name for name in tracked if name in {"CLAUDE.md", ".claude/settings.json"}},
            {"CLAUDE.md", ".claude/settings.json"},
        )
        self.assertEqual(read("CLAUDE.md"), "@AGENTS.md\n")

    def test_personal_agent_files_and_runtime_paths_are_ignored(self):
        for name in LOCAL_AGENT_PATHS:
            with self.subTest(name=name):
                result = subprocess.run(  # noqa: S603 - fixed Git command and contract paths
                    ["git", "check-ignore", "-v", name],  # noqa: S607
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                # Global excludes must not hide a missing repository ignore rule.
                source, match = result.stdout.rstrip("\n").split("\t")
                self.assertEqual(source.split(":", 2)[::2], [".gitignore", name])
                self.assertEqual(match, name)

    def test_the_check_reports_a_tracked_mention_and_ignores_the_ignore_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)  # noqa: S607
            (root / ".gitignore").write_text(f"{LOCAL_AGENT_FILES[0]}\n", encoding="utf-8")
            (root / "guide.md").write_text(
                "CLAUDE.md and .claude/settings.json are shared\n"
                + "\n".join(f"see {name}" for name in LOCAL_AGENT_FILES)
                + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=root, check=True)  # noqa: S607

            self.assertEqual(
                tracked_mentions_of_local_agent_files(root),
                ["guide.md:2", "guide.md:3", "guide.md:4"],
            )

    def test_contributing_names_every_pdm_command_of_the_project(self):
        # Every entry point in pyproject.toml is a command a contributor may need; the
        # command tables of CONTRIBUTING.md are where they look it up.
        with (ROOT / "pyproject.toml").open("rb") as handle:
            scripts = tomllib.load(handle)["tool"]["pdm"]["scripts"]
        commands = [name for name in scripts if not name.startswith("_")]
        contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")

        self.assertTrue(commands)
        self.assertEqual(
            [
                name
                for name in commands
                if not re.search(rf"pdm run {re.escape(name)}(?![\w-])", contributing)
            ],
            [],
        )

    def test_quickstart_links_to_the_installer_target_interface(self):
        quickstart = (ROOT / "QUICKSTART.md").read_text(encoding="utf-8")
        target_interface = ROOT / "docs" / "installer-targets.md"

        self.assertIn("[installer target interface](docs/installer-targets.md)", quickstart)
        self.assertTrue(target_interface.is_file())
        self.assertIn(
            "check prerequisites → install → configure → verify",
            " ".join(target_interface.read_text(encoding="utf-8").split()),
        )

    def test_request_identification_guide_is_linked_from_entry_documents(self):
        guide = "docs/request-identification.md"
        guide_text = " ".join(read(guide).split())

        self.assertTrue((ROOT / guide).is_file())
        self.assertIn(f"[request identification guide]({guide})", read("README.md"))
        self.assertIn(
            f"[request identification guide](../{guide})",
            read("acceptance/README.md"),
        )
        self.assertIn(
            '"$SERVER_VENV/bin/python" -m nci_sip_mcp.traffic_identity show',
            guide_text,
        )
        self.assertIn(
            '"$ACCEPTANCE_VENV/bin/python" -m nci_sip_acceptance.traffic_identity show',
            guide_text,
        )
        # The guide's three label examples are the labels the code renders, with placeholders.
        configured = IdentitySnapshot("0" * 32, "1.2.3")
        unconfigured = IdentitySnapshot(None, "1.2.3")
        acceptance = acceptance_identity.product_user_agent(
            acceptance_identity.IdentitySnapshot(None, "1.2.3")
        )
        for label in (installation_label(configured), user_agent(unconfigured), acceptance):
            with self.subTest(label=label):
                example = label.replace("1.2.3", "<v>").replace("0" * 32, "<32 lowercase hex>")
                self.assertIn(f"`{example}`", guide_text)
        self.assertNotIn("pdm run --working-dir acceptance", guide_text)
        self.assertIn(
            "pdm run python -m nci_sip_acceptance.traffic_identity show",
            guide_text,
        )

    def test_quickstart_export_example_does_not_use_a_literal_identity(self):
        exports = [
            line.strip()
            for line in QUICKSTART.splitlines()
            if line.strip().startswith("export NCI_SIP_INSTALLATION_ID=")
        ]

        self.assertTrue(exports, "QUICKSTART should show the identity setting")
        for export in exports:
            with self.subTest(export=export):
                self.assertNotRegex(
                    export,
                    r"=(?:[0-9a-f]{32}|'[0-9a-f]{32}'|\"[0-9a-f]{32}\")(?=$|[\s#;&|])",
                )

    def test_every_repository_url_in_the_documents_names_this_repository(self):
        # Both canonical names remain in use during the released-installer transition.
        tracked = subprocess.run(
            ["git", "ls-files", "*.md", "*.yaml", "*.yml", "*.json", "*.toml"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        foreign = [
            f"{name}:{number}"
            for name in tracked
            for number, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), 1)
            for owner in re.findall(r"github\.com/([A-Za-z0-9_.-]+)/nci-sip?-mcp", line)
            if owner != "CBIIT"
        ]

        self.assertTrue(tracked)
        self.assertEqual(foreign, [])

    def test_current_repository_badges_use_canonical_plain_and_encoded_urls(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        base = "https://github.com/CBIIT/nci-sip-mcp"
        coverage = (
            "https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com"
            "%2FCBIIT%2Fnci-sip-mcp%2Fcoverage-badges%2F"
        )
        self.assertEqual(
            re.findall(r"https[^)\s]+", "\n".join(readme.splitlines()[:7])),
            [
                base + "/actions/workflows/ci.yml/badge.svg?branch=main",
                base + "/actions/workflows/ci.yml?query=branch%3Amain",
                base + "/actions/workflows/codeql.yml/badge.svg?branch=main",
                base + "/actions/workflows/codeql.yml?query=branch%3Amain",
                "https://api.scorecard.dev/projects/github.com/CBIIT/nci-sip-mcp/badge",
                "https://scorecard.dev/viewer/?uri=github.com/CBIIT/nci-sip-mcp",
                coverage + "server.json",
                base + "/blob/coverage-badges/provenance.json",
                coverage + "harness.json",
                base + "/blob/coverage-badges/provenance.json",
            ],
        )

    def test_repository_rename_keeps_released_install_commands_compatible(self):
        paths = ("docs/installer-targets.md", "docs/local-guide.md")
        commands = [
            line
            for name in paths
            for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
            if "git+https://github.com/CBIIT/" in line
        ]
        self.assertEqual(
            commands,
            [
                '"$INSTALLER_VENV/bin/python" -m pip install --no-deps "nci-sip-mcp @ git+https://github.com/CBIIT/nci-sip-mcp@${RELEASE_TAG}"',
                '"$INSTALLER_VENV/bin/python" -m pip install "nci-si-mcp @ git+https://github.com/CBIIT/nci-sip-mcp@${PRE_SIP_TAG}"',
                '"$INSTALLER_VENV/bin/python" -m pip install "nci-si-mcp @ git+https://github.com/CBIIT/nci-si-mcp@${LEGACY_RELEASE_TAG}"',
                '"$SERVER_VENV/bin/python" -m pip install "nci-sip-mcp[server] @ git+https://github.com/CBIIT/nci-sip-mcp@vX.Y.Z"',
                '"$INDEX_VENV/bin/python" -m pip install "nci-sip-mcp[server,index] @ git+https://github.com/CBIIT/nci-sip-mcp@vX.Y.Z"',
            ],
        )

    def test_container_attestation_examples_keep_current_and_historical_identities(self):
        commands = [
            line.strip()
            for line in read("docs/container.md").splitlines()
            if line.strip().startswith("`gh attestation verify ")
        ]
        self.assertEqual(
            commands,
            [
                (
                    "`gh attestation verify oci://ghcr.io/cbiit/nci-sip-mcp@sha256:<digest> "
                    "--repo CBIIT/nci-sip-mcp --signer-workflow "
                    "CBIIT/nci-sip-mcp/.github/workflows/release.yml`."
                ),
                (
                    "`gh attestation verify oci://ghcr.io/cbiit/nci-si-mcp@sha256:<digest> "
                    "--repo CBIIT/nci-si-mcp --signer-workflow "
                    "CBIIT/nci-si-mcp/.github/workflows/release.yml`."
                ),
            ],
        )

    def test_implementation_plan_keeps_its_dated_pre_sip_package_and_settings(self):
        plan = read("docs/implementation-plan.md")
        dated_baseline = plan.split("\n## 9. Acceptance suite", 1)[0]
        self.assertIn("how `nci_si_mcp` is extended", dated_baseline)
        self.assertIn("`nci_si_mcp.platform`", dated_baseline)
        self.assertIn("src/nci_si_mcp/", dated_baseline)
        self.assertIn("Settings after the change. `NCI_SI_EVS_BASE_URL`", dated_baseline)
        self.assertIn("`NCI_SI_CADSR_CREDENTIAL`", dated_baseline)
        self.assertNotIn("NCI_SIP_", dated_baseline)

    def test_pre_sip_canonical_origin_command_sets_a_real_compatible_tag(self):
        document = (ROOT / "docs/installer-targets.md").read_text(encoding="utf-8")
        section = document.split("### Pre-SIP package release\n", 1)[1]
        section = section.split("\n### ", 1)[0]
        assignments = re.findall(r"^PRE_SIP_TAG=(v\d+\.\d+\.\d+)$", section, re.MULTILINE)
        self.assertEqual(assignments, ["v0.39.2"])
        project = tomllib.loads(
            subprocess.check_output(  # noqa: S603 - fixed Git inspection of a verified docs tag
                ["git", "show", f"{assignments[0]}:pyproject.toml"],  # noqa: S607
                cwd=ROOT,
                text=True,
            )
        )
        self.assertEqual(project["project"]["name"], "nci-si-mcp")
        self.assertIn("`v0.29.1` or later while still pre-SIP", section)
        self.assertIn(
            '"nci-si-mcp @ git+https://github.com/CBIIT/nci-sip-mcp@${PRE_SIP_TAG}"',
            section,
        )
        self.assertIn("v0.28.0 or v0.29.0", document)

    def test_every_file_in_docs_has_a_lower_case_name(self):
        # Owner's rule: names in docs/ differ by meaning, never by case alone.
        names = [path.name for path in (ROOT / "docs").iterdir()]

        self.assertTrue(names)
        self.assertEqual([name for name in names if name != name.lower()], [])

    def test_the_platform_statement_exists_once_and_the_setup_documents_link_to_it(self):
        statement = "Supported platforms: macOS (primary) and Linux, with a POSIX shell."
        holders = [name for name in tracked_documents() if statement in read(name)]
        links = {
            "README.md": "QUICKSTART.md",
            "CONTRIBUTING.md": "QUICKSTART.md",
            "docs/container.md": "../QUICKSTART.md",
            "docs/local-validation.md": "../QUICKSTART.md",
            "docs/companion-containers.md": "../QUICKSTART.md",
            "docs/documentation-site.md": "../QUICKSTART.md",
        }

        self.assertEqual(holders, ["QUICKSTART.md"])
        self.assertIn("\n### Platforms and prerequisites\n", read("QUICKSTART.md"))
        self.assertEqual(
            [
                name
                for name, target in links.items()
                if f"]({target}#platforms-and-prerequisites)" not in read(name)
            ],
            [],
        )

    def test_only_conduct_holds_the_contact_address_and_entry_documents_link_conduct(self):
        address = "hannes.niedner@nih.gov"
        holders = [name for name in tracked_documents() if address in read(name)]

        self.assertEqual(holders, ["CODE_OF_CONDUCT.md"])
        self.assertEqual(
            [
                name
                for name in ("README.md", "CONTRIBUTING.md")
                if "](CODE_OF_CONDUCT.md)" not in read(name)
            ],
            [],
        )

    def test_shell_blocks_run_project_commands_through_pdm_run(self):
        # After `pdm install` the environment is not activated, so a bare `python -m ...`
        # or `nci-sip-mcp ...` fails for a new developer. The one exception installs the
        # released package with pip, which puts `nci-sip-mcp` on the PATH itself.
        released = {
            ("docs/local-guide.md", command)
            for command in (
                'python3.14 -m venv "$SERVER_VENV"',
                'python3.14 -m venv "$INDEX_VENV"',
                '"$INDEX_VENV/bin/nci-sip-mcp" index-sample C3262 C2991 C40704 C153397 C116938',
                '"$INDEX_VENV/bin/nci-sip-mcp" evaluate',
                '"$INDEX_VENV/bin/nci-sip-mcp" serve --transport streamable-http',
            )
        }
        bare = re.compile(
            r"(?:\w+=\S+\s+)*(?:python3?(?:\.\d+)?|nci-sip-mcp|pytest|ruff|basedpyright)\s"
        )
        found = [
            (name, number)
            for name in tracked_documents()
            for number, line in shell_lines(name)
            if bare.match(line + " ") and (name, line) not in released
        ]

        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
