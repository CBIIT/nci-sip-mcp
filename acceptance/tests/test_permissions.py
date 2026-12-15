"""Secured MCP behavior through an operator-supplied local HTTP fixture adapter.

The adapter consumes the synthetic authority file and upstream environment. The suite
does not import a server implementation or select a production identity provider.
"""

import asyncio
import json
import re
import secrets
import shlex
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from http import HTTPStatus
from threading import Barrier

import httpx2
import pytest
from mcp.shared.exceptions import MCPError

from nci_sip_acceptance.client import (
    ADAPTER_AUTHORITY_VARIABLE,
    ADAPTER_ENDPOINT_VARIABLE,
    open_remote_session,
    server_environment,
)
from nci_sip_acceptance.secured_adapter import (
    PUBLICATION_CHECK_SECONDS,
    START_SECONDS,
    published_endpoint,
)


class SecuredServer:
    def __init__(self, path, endpoint):
        self.path, self.endpoint = path, endpoint
        self.tokens = {name: secrets.token_urlsafe(24) for name in ("evs", "cadsr")}
        self.policies = {
            "evs": {"capabilities": ["get_concept"], "expires_at": time.time() + 300},
            "cadsr": {"capabilities": ["get_data_element"], "expires_at": time.time() + 300},
        }
        self.save()

    def save(self):
        self.path.write_text(json.dumps({"tokens": self.tokens, "policies": self.policies}))

    def connect(self, actor):
        return open_remote_session(self.endpoint, "Bearer " + self.tokens[actor])

    def request(self, actor, method, **params):
        params["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "acceptance", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        return httpx2.post(
            self.endpoint,
            headers={
                "Authorization": "Bearer " + self.tokens[actor],
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2026-07-28",
                "Mcp-Method": method,
                **({"Mcp-Name": params["name"]} if "name" in params else {}),
            },
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )


@pytest.mark.gate
@pytest.mark.requirement("X-28")
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer not-a-valid-token"},
        {"X-Forwarded-User": "evs", "X-Forwarded-Tenant": "tenant"},
    ],
    ids=["missing", "invalid", "spoofed"],
)
def test_unauthenticated_and_spoofed_callers_cannot_enter_mcp(secured_server, upstream, headers):
    response = httpx2.post(
        secured_server.endpoint,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
        },
    )
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert response.headers["cache-control"] == "no-store"
    assert "www-authenticate" in response.headers
    assert upstream.log() == []


@pytest.mark.gate
@pytest.mark.requirement("X-28")
def test_public_probes_reveal_only_status_and_reject_an_untrusted_host(secured_server):
    base = secured_server.endpoint.removesuffix("/mcp")
    for path, expected in (("/health", "ok"), ("/ready", "ready")):
        response = httpx2.get(base + path)
        assert response.status_code == HTTPStatus.OK
        assert response.json() == {"status": expected}
        assert response.headers["cache-control"] == "no-store"
        refused = httpx2.get(base + path, headers={"Host": "untrusted.example"})
        assert refused.status_code == HTTPStatus.MISDIRECTED_REQUEST


_STARTUP_STAGE = re.compile(
    rb'\{"secured_fixture_startup": "(adapter-entered|settings-loaded|application-created|'
    rb"listening|socket-error|socket-address-error|bind-error|listen-error|publish-error|"
    rb'workers-refused)", '
    rb'"ns": ([0-9]{1,20})(?:, "errno": ([0-9]{1,5}))?\}\n'
)


def _adapter_stages(log):
    # The operator command can write arbitrary output. Include only the furnished adapter's
    # closed stage names and numeric fields, with at most one observation per stage.
    stages = {}
    with log.open("rb") as output:
        for line in output:
            if match := _STARTUP_STAGE.fullmatch(line):
                stage = match[1].decode("ascii")
                details = {"errno": int(match[3])} if match[3] else {}
                stages.setdefault(stage, {"stage": stage, "ns": int(match[2]), **details})
    return list(stages.values())


async def _health_status(endpoint: str, deadline: float) -> int | str:
    remaining = deadline - time.monotonic()
    # asyncio.run's standard event loop uses the same monotonic clock as startup.
    budget = asyncio.timeout_at(deadline)
    try:
        if remaining > 0:
            async with budget, httpx2.AsyncClient(trust_env=False) as client:
                status = (await client.get(endpoint + "/health", timeout=remaining)).status_code
            # A completed operation can return before the event loop delivers cancellation.
            if time.monotonic() < deadline:
                return status
    except httpx2.ConnectError as error:
        if time.monotonic() < deadline:
            return type(error).__name__
    except TimeoutError:
        if not budget.expired():
            raise
    raise httpx2.ReadTimeout("Secured fixture adapter health probe exceeded its startup deadline")


def _wait_ready(process, endpoint, deadline, log, launch_ns):
    port = int(endpoint.rsplit(":", 1)[1])
    first_probe = last_probe = None
    try:
        while process.poll() is None and time.monotonic() < deadline:
            status = asyncio.run(_health_status(endpoint, deadline))
            if status == HTTPStatus.OK:
                return
            last_probe = {"ns": time.monotonic_ns(), "status": status}
            if first_probe is None:
                first_probe = last_probe
            gap = max(0.0, deadline - time.monotonic())
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=min(PUBLICATION_CHECK_SECONDS, gap))
    except httpx2.TransportError as error:
        last_probe = {"ns": time.monotonic_ns(), "status": type(error).__name__}
        _note_startup(error, process, port, log, launch_ns, first_probe or last_probe, last_probe)
        raise
    error = RuntimeError("Secured fixture adapter did not become ready")
    _note_startup(error, process, port, log, launch_ns, first_probe, last_probe)
    raise error


def _start_endpoint(process, publication, log, launch_ns):
    deadline = time.monotonic() + START_SECONDS
    try:
        endpoint = published_endpoint(process, publication, deadline)
    except (OSError, ValueError, RuntimeError) as error:
        _note_startup(error, process, None, log, launch_ns, None, None)
        raise
    _wait_ready(process, endpoint, deadline, log, launch_ns)
    return endpoint


def _note_startup(error, process, port, log, launch_ns, first_probe, last_probe):
    exit_code = process.poll()
    reason = "process-exited" if exit_code is not None else "deadline"
    if isinstance(error, httpx2.TransportError):
        reason = "probe-error"
    elif isinstance(error, (OSError, ValueError)):
        reason = "publication-error"
    evidence = {
        "reason": reason,
        "assigned_port": port,
        "launch_ns": launch_ns,
        "failure_ns": time.monotonic_ns(),
        "exit_code": exit_code,
        "first_probe": first_probe,
        "last_probe": last_probe,
        "adapter_stages": _adapter_stages(log),
    }
    error.add_note("Secured fixture startup: " + json.dumps(evidence))


@contextmanager
def _process(command, environment, log):
    with log.open("w") as output:
        process = subprocess.Popen(  # noqa: S603 - operator-supplied fixture adapter
            shlex.split(command), env=environment, stdout=output, stderr=output
        )
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.fixture
def secured_server(target, upstream, tmp_path):
    command = target.security_server
    if not command:
        pytest.skip(
            "No secured fixture adapter supplied; this is not evidence of secured conformance"
        )
    if upstream is None:
        pytest.skip(
            "Synthetic authority is fixture-only; production identity is separately validated"
        )
    publication = tmp_path / "endpoint"
    server = SecuredServer(tmp_path / "authority.json", None)
    environment = server_environment("fixture", tmp_path / "data", upstream.url) | {
        ADAPTER_AUTHORITY_VARIABLE: str(server.path),
        ADAPTER_ENDPOINT_VARIABLE: str(publication),
    }
    server.log = tmp_path / "server.log"
    launch_ns = time.monotonic_ns()
    try:
        with _process(command, environment, server.log) as process:
            endpoint = _start_endpoint(process, publication, server.log, launch_ns)
            server.endpoint = endpoint + "/mcp"
            yield server
    finally:
        # tmp_path owns the nonsecret record. Removing an invalid record here could mask refusal.
        server.path.unlink(missing_ok=True)
        server.log.unlink(missing_ok=True)


@pytest.mark.gate
@pytest.mark.requirement("X-25")
@pytest.mark.parametrize("actor,tool", [("evs", "get_concept"), ("cadsr", "get_data_element")])
def test_each_caller_sees_only_its_permitted_tools_and_resources(secured_server, actor, tool):
    with secured_server.connect(actor) as client:
        tools = client.list_tools()
        assert [row.name for row in tools.tools] == [tool]
        assert (tools.ttl_ms, tools.cache_scope) == (0, "private")
        assert client.list_prompts().prompts == []
        assert client.list_resources().resources == []
        templates = client.list_resource_templates().resource_templates
        expected = (
            ["ncit://concept/{release}/{code}"]
            if actor == "evs"
            else ["cadsr://data-element/{publicId}", "cadsr://data-element/{publicId}/{version}"]
        )
        assert sorted(str(row.uri_template) for row in templates) == sorted(expected)


@pytest.mark.gate
@pytest.mark.requirement("X-25", "X-27")
def test_a_guessed_tool_is_refused_without_upstream_reads_or_sensitive_logs(
    secured_server, upstream
):
    with secured_server.connect("cadsr") as client:
        result = client.call_tool("get_concept", {"code": "caller-sensitive-value"})
    assert result.is_error
    assert result.structured_content["error"]["code"] == "permission_denied"
    assert upstream.log() == []
    assert "caller-sensitive-value" not in str(result)
    logged = secured_server.log.read_text()
    assert all(token not in logged for token in secured_server.tokens.values())
    assert "caller-sensitive-value" not in logged


@pytest.mark.gate
@pytest.mark.requirement("X-25")
def test_guessed_resources_and_prompts_cannot_bypass_permissions(secured_server, upstream):
    with secured_server.connect("cadsr") as client:
        with pytest.raises(MCPError) as resource:
            client.read_resource("ncit://concept/26.09d/C3262")
        assert resource.value.data["error"]["code"] == "permission_denied"
        with pytest.raises(MCPError) as prompt:
            client.get_prompt("protocol_authoring", {"concepts": "C3262"})
        assert prompt.value.data["error"]["code"] == "permission_denied"
    assert upstream.log() == []


@pytest.mark.gate
@pytest.mark.requirement("X-27")
def test_explicit_release_content_and_discovery_disable_shared_http_caching(secured_server, pinned):
    for method, arguments in (
        ("tools/call", {"name": "get_concept", "arguments": pinned | {"code": "C3262"}}),
        ("server/discover", {}),
    ):
        response = secured_server.request("evs", method, **arguments)
        assert response.status_code == HTTPStatus.OK, response.text
        assert response.headers["cache-control"] == "no-store"
        result = response.json()["result"]
        hints = result["_meta"] if method == "tools/call" else result
        assert (hints["ttlMs"], hints["cacheScope"]) == (0, "private")


@pytest.mark.gate
@pytest.mark.requirement("X-27")
def test_revoked_and_expired_policy_deny_the_next_request(secured_server, pinned, upstream):
    with secured_server.connect("evs") as client:
        assert not client.call_tool("get_concept", pinned | {"code": "C3262"}).is_error
        before = list(upstream.log())
        for policy in (
            {"capabilities": [], "expires_at": time.time() + 300},
            {"capabilities": ["get_concept"], "expires_at": 0},
        ):
            secured_server.policies["evs"] = policy
            secured_server.save()
            denied = client.call_tool("get_concept", pinned | {"code": "C3262"})
            assert denied.is_error
            assert denied.structured_content["error"]["code"] == "permission_denied"
            assert upstream.log() == before


@pytest.mark.gate
@pytest.mark.requirement("X-26")
@pytest.mark.parametrize(
    "parent,arguments",
    [
        ("ground_value", {"conceptCode": "C3262"}),
        ("expand_cohort", {"conceptCode": "C3262"}),
        ("harmonize_data_dictionary", {"columns": [{"name": "stage", "sampleValues": ["II"]}]}),
    ],
)
def test_allowed_workflows_cannot_read_denied_children(secured_server, upstream, parent, arguments):
    secured_server.policies["evs"]["capabilities"] = [parent]
    secured_server.save()
    with secured_server.connect("evs") as client:
        denied = client.call_tool(parent, arguments)
    assert denied.is_error
    assert denied.structured_content["error"]["code"] == "permission_denied"
    assert upstream.log() == []


@pytest.mark.gate
@pytest.mark.requirement("X-27")
def test_concurrent_verified_callers_keep_separate_catalogues_and_results(secured_server, pinned):
    together = Barrier(2)

    def actor_call(actor):
        with secured_server.connect(actor) as client:
            tools = [row.name for row in client.list_tools().tools]
            together.wait(timeout=10)
            concept = client.call_tool("get_concept", pinned | {"code": "C3262"})
            element = client.call_tool("get_data_element", {"publicId": "2200604"})
            return tools, concept, element

    with ThreadPoolExecutor(max_workers=2) as pool:
        evs, cadsr = list(pool.map(actor_call, ["evs", "cadsr"]))
    assert evs[0] == ["get_concept"]
    assert evs[1].structured_content["code"] == "C3262"
    assert evs[2].structured_content["error"]["code"] == "permission_denied"
    assert cadsr[0] == ["get_data_element"]
    assert cadsr[1].structured_content["error"]["code"] == "permission_denied"
    assert cadsr[2].structured_content["publicId"] == "2200604"


@pytest.mark.gate
@pytest.mark.requirement("X-26")
@pytest.mark.parametrize(
    "missing",
    [
        "get_concept",
        "find_data_elements_for_concept",
        "search_concepts",
        "resolve_stored_value",
        "get_code_map",
    ],
)
def test_grounding_checks_each_selected_child_before_any_read(secured_server, upstream, missing):
    required = {
        "ground_value",
        "get_concept",
        "find_data_elements_for_concept",
        "search_concepts",
        "resolve_stored_value",
        "get_code_map",
    }
    secured_server.policies["evs"]["capabilities"] = sorted(required - {missing})
    secured_server.save()
    with secured_server.connect("evs") as client:
        result = client.call_tool("ground_value", {"text": "Neoplasm", "commons": "CRDC"})
    assert result.is_error
    assert result.structured_content["error"]["code"] == "permission_denied"
    assert upstream.log() == []


@pytest.mark.gate
@pytest.mark.requirement("X-27")
def test_missing_policy_never_falls_back_to_trusted_local_access(secured_server, pinned, upstream):
    del secured_server.policies["evs"]
    secured_server.save()
    response = secured_server.request(
        "evs", "tools/call", name="get_concept", arguments=pinned | {"code": "C3262"}
    )
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["result"]["structuredContent"]["error"]["code"] == "permission_denied"
    assert upstream.log() == []
