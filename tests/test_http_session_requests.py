import asyncio
import threading
from contextlib import asynccontextmanager
from dataclasses import replace
from itertools import product
from time import time
from unittest.mock import patch

import httpx2
from mcp.server.auth.middleware.auth_context import get_access_token

from fakes import LocalPolicy
from nci_sip_mcp.permissions import Authority
from nci_sip_mcp.transport import SessionRequestGuard, create_http_app
from test_http_access import GovernedFixture
from test_release_selection import initialize_http
from test_transport import concept_response, http_app, result

RUNNING_ID = 7


class SessionPolicy(LocalPolicy):
    """One user with a token in each of two tenants."""

    def __init__(self, tenant):
        super().__init__()
        self.tenant = tenant
        self.bundle = replace(self.bundle, authority_resolver=self.resolve)

    async def verify_token(self, token):
        tenants = {"own": self.tenant, "foreign": "other"}
        if token not in tenants:
            return None
        claims = {**(self.token.claims or {}), "tenant": tenants[token]}
        return self.token.model_copy(update={"token": token, "claims": claims})

    async def resolve(self):
        token = get_access_token()
        if token is None:
            return None
        principal = replace(self.principal, tenant=(token.claims or {})["tenant"])
        return Authority(principal, self.capabilities, "v1", time() + 60)


class SessionRequestTest(GovernedFixture):
    def configured(self):
        return replace(super().configured(), http_sessions="stateful")

    @asynccontextmanager
    async def running_call(self, tenant="tenant"):
        """A client, its session and a call that waits in EVS until `release` is set."""
        policy = SessionPolicy(tenant)
        entered, release = threading.Event(), threading.Event()
        read = self.evs.get_concept

        def held(*args, **kwargs):
            entered.set()
            release.wait(10)
            return read(*args, **kwargs)

        with (
            patch("test_http_access.integration", return_value=policy.bundle),
            patch.object(self.evs, "get_concept", held),
        ):
            async with http_app(self.configured(), self.context) as client:
                client.headers["Authorization"] = "Bearer own"
                headers = await initialize_http(client)
                call = asyncio.create_task(
                    concept_response(client, headers, request_id=RUNNING_ID, release="26.06e")
                )
                self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                try:
                    yield client, headers, call, release
                finally:
                    release.set()
                    call.cancel()

    async def send_while_running(self, token, message):
        """Send one message while the first call runs, then let that call finish."""
        async with self.running_call() as (client, headers, call, release):
            sent = {**headers, "Authorization": f"Bearer {token}"}
            answer = await asyncio.wait_for(client.post("/mcp", headers=sent, json=message), 10)
            release.set()
            return await asyncio.wait_for(call, 10), answer

    def assert_answered(self, response):
        self.assertEqual(response.json()["id"], RUNNING_ID)
        self.assertEqual(result(response)["structuredContent"]["code"], "C3262")

    def test_a_request_id_that_is_still_in_use_in_the_session_is_refused(self):
        # 7, "7" and "07" count as the same id; the last one is reserved.
        for request_id in (RUNNING_ID, str(RUNNING_ID), f"0{RUNNING_ID}", "_GET_stream"):
            with self.subTest(request_id=request_id):
                ping = {"jsonrpc": "2.0", "id": request_id, "method": "ping"}
                first, second = asyncio.run(self.send_while_running("own", ping))
                self.assert_answered(first)
                self.assertEqual(second.status_code, 400)
                self.assertEqual(second.json()["id"], request_id)
                self.assertEqual(second.json()["error"]["code"], -32600)
                self.assertIn("already in use", second.json()["error"]["message"])
                self.assertEqual(second.headers["cache-control"], "no-store")

    def test_a_request_id_in_use_in_one_session_is_free_in_another_of_the_same_owner(self):
        async def scenario():
            async with self.running_call() as (client, headers, call, release):
                other = await initialize_http(client)
                self.assertNotEqual(other["Mcp-Session-Id"], headers["Mcp-Session-Id"])
                ping = {"jsonrpc": "2.0", "id": RUNNING_ID, "method": "ping"}
                second = await asyncio.wait_for(client.post("/mcp", headers=other, json=ping), 10)
                self.assertFalse(call.done(), "the first request must still be running")
                release.set()
                self.assert_answered(await asyncio.wait_for(call, 10))
                return second

        second = asyncio.run(scenario())
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json(), {"jsonrpc": "2.0", "id": RUNNING_ID, "result": {}})

    def test_the_signed_in_owner_can_listen_to_a_session_and_end_it(self):
        policy = SessionPolicy("tenant")

        async def scenario():
            app = create_http_app(self.configured(), context=self.context)
            opened = asyncio.get_running_loop().create_future()

            async def observed(scope, receive, send):
                async def report(message):
                    if scope.get("method") == "GET" and message["type"] == "http.response.start":
                        opened.set_result(message["status"])
                    await send(message)

                await app(scope, receive, report)

            async with (
                app.router.lifespan_context(app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(observed),
                    base_url="http://127.0.0.1:8000",
                    headers={"Authorization": "Bearer own"},
                ) as client,
            ):
                headers = await initialize_http(client)
                listening = asyncio.create_task(client.get("/mcp", headers=headers))
                try:
                    # The stream stays open until the session ends.
                    self.assertEqual(await asyncio.wait_for(opened, 10), 200)
                    ended = await asyncio.wait_for(client.delete("/mcp", headers=headers), 10)
                    self.assertEqual(ended.status_code, 200)
                    self.assertEqual((await asyncio.wait_for(listening, 10)).status_code, 200)
                finally:
                    listening.cancel()

        with patch("test_http_access.integration", return_value=policy.bundle):
            asyncio.run(scenario())

    def test_a_session_refuses_every_message_of_another_tenant(self):
        messages = (
            {"jsonrpc": "2.0", "id": RUNNING_ID, "method": "ping"},
            {"jsonrpc": "2.0", "id": 99, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": "_GET_stream", "method": "ping"},
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": RUNNING_ID},
            },
        )
        for message in messages:
            with self.subTest(method=message["method"], id=message.get("id")):
                first, second = asyncio.run(self.send_while_running("foreign", message))
                self.assert_answered(first)
                self.assertEqual(second.status_code, 404)

    def test_a_session_refuses_delete_and_get_of_another_tenant(self):
        async def scenario():
            async with self.running_call() as (client, headers, call, release):
                foreign = {**headers, "Authorization": "Bearer foreign"}
                ended = await client.delete("/mcp", headers=foreign)
                self.assertEqual(ended.status_code, 404)
                listening = await asyncio.wait_for(client.get("/mcp", headers=foreign), 5)
                self.assertEqual(listening.status_code, 404)
                release.set()
                self.assert_answered(await asyncio.wait_for(call, 5))

        asyncio.run(scenario())

    def test_a_reserved_request_id_does_not_hide_that_a_session_is_unknown(self):
        async def scenario():
            async with self.running_call() as (client, headers, _call, _release):
                unknown = {**headers, "Mcp-Session-Id": "0" * 32}
                ping = {"jsonrpc": "2.0", "id": "_GET_stream", "method": "ping"}
                return await asyncio.wait_for(client.post("/mcp", headers=unknown, json=ping), 10)

        self.assertEqual(asyncio.run(scenario()).status_code, 404)

    def initialized(self, tenant, *, installed, sessions):
        """The status of an initialize request whose verified token names `tenant`."""
        policy = SessionPolicy(tenant)
        settings = replace(
            self.configured() if installed else self.settings, http_sessions=sessions
        )
        injected = {
            "auth": policy.bundle.auth,
            "token_verifier": policy,
            "authority_resolver": policy.resolve,
        }

        async def scenario():
            async with http_app(
                settings, self.context, **({} if installed else injected)
            ) as client:
                return await client.post(
                    "/mcp",
                    headers={
                        "Authorization": "Bearer own",
                        "Accept": "application/json, text/event-stream",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )

        with patch("test_http_access.integration", return_value=policy.bundle):
            return asyncio.run(scenario()).status_code

    def test_a_token_whose_tenant_is_not_text_is_refused(self):
        class Named:
            def __str__(self):
                return "tenant"

        for installed, sessions in product((True, False), ("stateful", "stateless")):
            for tenant in (7, True, ["tenant"], {"id": "tenant"}, Named()):
                with self.subTest(tenant=tenant, installed=installed, sessions=sessions):
                    status = self.initialized(tenant, installed=installed, sessions=sessions)
                    self.assertEqual(status, 401)
            for tenant in ("tenant", None):
                with self.subTest(tenant=tenant, installed=installed, sessions=sessions):
                    status = self.initialized(tenant, installed=installed, sessions=sessions)
                    self.assertEqual(status, 200)

    def test_sessions_with_a_caller_policy_need_a_token_verifier(self):
        # Without a verified token nothing tells the owners of two sessions apart.
        resolve = SessionPolicy("tenant").resolve
        stateful = replace(self.settings, http_sessions="stateful")
        with self.assertRaisesRegex(ValueError, "token verifier"):
            create_http_app(stateful, context=self.context, authority_resolver=resolve)

    def test_a_client_that_leaves_while_sending_ends_quietly(self):
        parts = iter(
            (
                {"type": "http.request", "body": b'{"jsonrpc"', "more_body": True},
                {"type": "http.disconnect"},
            )
        )
        scope = {"type": "http", "method": "POST", "headers": [(b"mcp-session-id", b"any")]}
        reached, sent = [], []

        async def app(inner_scope, _receive, _send):
            reached.append(inner_scope)

        async def receive():
            return next(parts)

        async def send(message):
            sent.append(message)

        asyncio.run(SessionRequestGuard(app)(scope, receive, send))
        self.assertEqual((reached, sent), ([], []))

    def test_a_protocol_without_sessions_may_repeat_a_request_id(self):
        entered, release = threading.Semaphore(0), threading.Event()
        read = self.evs.get_concept

        def held(*args, **kwargs):
            entered.release()
            release.wait(10)
            return read(*args, **kwargs)

        message = {
            "jsonrpc": "2.0",
            "id": RUNNING_ID,
            "method": "tools/call",
            "params": {
                "name": "get_concept",
                "arguments": {"terminology": "ncit", "code": "C3262", "release": "26.06e"},
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            },
        }
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/call",
            "Mcp-Name": "get_concept",
            "Mcp-Session-Id": "left-over",
        }

        async def scenario():
            async with http_app(self.settings, self.context) as client:
                calls = [
                    asyncio.create_task(client.post("/mcp", headers=headers, json=message))
                    for _ in range(2)
                ]
                try:
                    for _ in calls:
                        await asyncio.to_thread(entered.acquire, timeout=5)
                finally:
                    release.set()
                for call in calls:
                    self.assert_answered(await call)

        with patch.object(self.evs, "get_concept", held):
            asyncio.run(scenario())

    def test_a_request_id_is_free_again_after_its_answer(self):
        async def scenario():
            async with self.running_call() as (client, headers, call, release):
                release.set()
                self.assert_answered(await call)
                again = await concept_response(
                    client, headers, request_id=RUNNING_ID, release="26.06e"
                )
                self.assert_answered(again)

        asyncio.run(scenario())
