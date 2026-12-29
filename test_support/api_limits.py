"""The real upstream clients on a fake wire and a fake clock, for start limits and pauses.

Nothing here opens a socket. The production code keeps to two seams that exist without these
tests: it reads time from `bounds.monotonic`, as the call deadline does, and it waits through the
`sleep` of the `HttpClient` that has to wait.
"""

import io
import json
import os
import re
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.message import Message
from time import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import httpx2
from mcp.server.auth.middleware.auth_context import get_access_token

from fakes import (
    FakeResponse,
    LocalPolicy,
    MCPSessionTestCase,
    catalogue_rows,
    concept,
    data_element,
    terminology_row,
)
from nci_sip_mcp.admission import Admission
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.permissions import Authority, Principal
from nci_sip_mcp.transport import create_http_app

# Each API group with the setting for its starts in one second.
RATE_SETTINGS = {
    "evs": "NCI_SIP_EVS_STARTS_PER_SECOND",
    "cadsr": "NCI_SIP_CADSR_STARTS_PER_SECOND",
    "ssis": "NCI_SIP_SSIS_STARTS_PER_SECOND",
}
PILOT_RATES = dict.fromkeys(RATE_SETTINGS, 4)
# Reserved names: a request that escaped the fake wire could not resolve.
BASE_URLS = {
    "NCI_SIP_EVS_BASE_URL": "http://evs.invalid",
    "NCI_SIP_EVS_FHIR_BASE_URL": "http://fhir.evs.invalid",
    "NCI_SIP_CADSR_BASE_URL": "http://cadsr.invalid",
    "NCI_SIP_CADSR_FTP_URL": "http://export.cadsr.invalid",
    "NCI_SIP_SSIS_SPARQL_URL": "http://ssis.invalid",
}
# Far more waits than any test needs: a limiter that never lets go fails instead of hanging.
MAX_WAITS = 5000


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.waits = 0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds

    def sleep(self, seconds):
        self.waits += 1
        if self.waits > MAX_WAITS:
            raise AssertionError("the caller waits for ever")
        self.advance(seconds)


@dataclass(frozen=True)
class Start:
    """One request that left the process, with the transport timeout it was given."""

    at: float
    api: str
    path: str
    timeout: float


class SlowBody(io.BytesIO):
    """A body that takes `seconds` to arrive after its headers."""

    def __init__(self, clock, seconds):
        super().__init__(b'{"message": "busy"}')
        self.clock, self.seconds = clock, seconds

    def read(self, size=-1):
        self.clock.advance(self.seconds)
        self.seconds = 0
        return super().read(size)

    read1 = read


def refused(status, retry_after=None, body=None):
    """An answer with an error status."""

    def answer():
        headers = Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        raise HTTPError("http://upstream.invalid", status, "", headers, body or io.BytesIO(b"{}"))

    return answer


def failing(error):
    def answer():
        raise error

    return answer


def chained(code):
    """A concept of a single line of descent: C1, C2, C3 and so on."""
    number = int(code[1:])
    return concept(
        code,
        active=True,
        children=[{"code": f"C{number + 1}", "name": f"Concept C{number + 1}", "leaf": False}],
    )


def evs_content(path, query):
    if path.endswith("/metadata/terminologies"):
        return [terminology_row()]
    if catalogue := re.search(r"/metadata/[^/]+/(roles|associations)$", path):
        return catalogue_rows(catalogue[1].removesuffix("s"))
    if codes := parse_qs(query).get("list"):
        return [chained(code) for code in codes[0].split(",")]
    single = re.search(r"/concept/[^/]+/(C\d+)$", path)
    return chained(single[1]) if single else None


def content(url):
    """What the APIs answer when they are well."""
    parts = urlsplit(url)
    if "/DataElement/" in parts.path:
        return {"DataElement": data_element("123")}
    if parts.path == "/sparql":
        return {"results": {"bindings": []}}
    return evs_content(parts.path, parts.query) or {"ok": True}


class Wire:
    """Answers with `script` in turn, then with content; records every start."""

    def __init__(self, clock):
        self.clock = clock
        self.starts: list[Start] = []
        self.script: list[Callable[[], object]] = []

    def open(self, request, timeout):
        parts = urlsplit(request.full_url)
        api = str(parts.hostname).split(".")[-2]
        self.starts.append(Start(self.clock.now, api, parts.path, timeout))
        if self.script and (answer := self.script.pop(0)()) is not None:
            return answer
        return FakeResponse(json.dumps(content(request.full_url)).encode())

    def offsets(self, since, api=None):
        """When requests started, in seconds after `since`."""
        return [round(start.at - since, 6) for start in self.starts if api in (None, start.api)]


class LimitedApiTestCase(MCPSessionTestCase):
    """`self.context` holds the real clients; each `restarted` call is a new server process."""

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.wire = Wire(self.clock)
        for target, replacement in (
            ("nci_sip_mcp.bounds.monotonic", self.clock.monotonic),
            ("nci_sip_mcp.http_client._open", self.wire.open),
            ("nci_sip_mcp.server._admission", Admission()),
        ):
            patcher = patch(target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.restarted()

    def configured(self, rates=None, **environment):
        """Settings as an operator gives them; `rates` maps an API group to its setting."""
        variables = BASE_URLS | {
            "NCI_SIP_DATA_DIR": str(self.settings.data_dir),
            "NCI_SIP_EVS_RETRY_BACKOFF_SECONDS": "0",
            **{RATE_SETTINGS[api]: str(rate) for api, rate in (rates or {}).items()},
        }
        with patch.dict(os.environ, variables | environment, clear=True):
            return Settings.from_env()

    def restarted(self, rates=None, **environment):
        self.settings = self.configured(rates, **environment)
        self.context = context = Context(self.settings)
        for client in (
            context.evs.http,
            context.fhir,
            context.cadsr.http,
            context.cadsr.match_http,
            context.cadsr.export_http,
            context.ssis.sparql_http,
        ):
            client.sleep = self.clock.sleep
        return context

    def steady(self):
        """Every API has answered well for long enough to be at its full rate; none is in use."""
        for _ in range(8):
            for client in (
                self.context.evs.http,
                self.context.cadsr.http,
                self.context.ssis.sparql_http,
            ):
                client.get_json("/warm")
            self.clock.advance(2)
        self.wire.starts.clear()
        return self.clock.now

    def tool(self, name, **arguments):
        result = self.session(lambda client: client.call_tool(name, arguments))
        return result.is_error, json.loads(result.content[0].text)

    def concept(self):
        return self.tool("get_concept", terminology="ncit", code="C1", release="26.06e")


class SessionOwners(LocalPolicy):
    """A token `subject/tenant/client/serial` is one verified principal; the serial is not."""

    async def verify_token(self, token):
        subject, tenant, client, _serial = token.split("/")
        claims = {"iss": "https://issuer.example", "tenant": tenant}
        return self.token.model_copy(
            update={"token": token, "subject": subject, "client_id": client, "claims": claims}
        )

    async def resolve(self):
        token = get_access_token()
        if token is None:
            return None
        tenant = (token.claims or {})["tenant"]
        principal = Principal(
            "https://issuer.example", token.subject or "", tenant, token.client_id
        )
        return Authority(principal, self.capabilities, "v1", time() + 60)


def governed_owners(_settings):
    return SessionOwners().bundle


GOVERNED = {
    "NCI_SIP_HTTP_AUTH_MODE": "required",
    "NCI_SIP_HTTP_AUTH_FACTORY": f"{__name__}:{governed_owners.__name__}",
}


@asynccontextmanager
async def serving(settings, context, wrapped=lambda app: app):
    """The HTTP application, or `wrapped` around it, and a client for it."""
    failure = None
    app = create_http_app(settings, context=context)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(wrapped(app)), base_url="http://127.0.0.1:8000"
        ) as client,
    ):
        endpoint = next(route.endpoint for route in app.routes if route.path == "/mcp")
        # Governed serving puts the SDK's authentication around the endpoint.
        client.manager = getattr(endpoint, "app", endpoint).session_manager
        try:
            yield client
        except Exception as error:  # noqa: BLE001 - raised again below
            failure = error
    if failure is not None:
        # Outside the application's task group, which would wrap it in an exception group.
        raise failure


def session_headers(token=None, session=None):
    return {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
        **({"Authorization": f"Bearer {token}"} if token else {}),
        **({"Mcp-Session-Id": session} if session else {}),
    }


async def open_session(client, token=None):
    """The answer to an initialize request; its `mcp-session-id` header names the session."""
    return await client.post(
        "/mcp",
        headers=session_headers(token),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "limits", "version": "1"},
            },
        },
    )


async def in_session(client, opened, token=None, method="ping", **params):
    """The answer to one request inside a session that `open_session` opened."""
    return await client.post(
        "/mcp",
        headers=session_headers(token, opened.headers["mcp-session-id"]),
        json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
    )
