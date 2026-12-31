"""One verified principal keeps at most four HTTP sessions open on a server (#1481).

The cap uses private names of the SDK's session manager, so these tests run the real one.
"""

import asyncio
from unittest.mock import patch

import anyio
from api_limits import (
    GOVERNED,
    PILOT_RATES,
    LimitedApiTestCase,
    in_session,
    open_session,
    serving,
    session_headers,
)
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

OWNER = "ada/lab/desk/1"
FULL = [200, 200, 200, 200, 503]


class SessionCapTestCase(LimitedApiTestCase):
    def setUp(self):
        super().setUp()
        self.restarted(PILOT_RATES, **GOVERNED)

    def serving(self, *wrapped):
        return serving(self.settings, self.context, *wrapped)

    async def fill(self, client, token=OWNER):
        """Open sessions until one more is refused; returns the four that are open."""
        opened = [await open_session(client, token) for _ in FULL]
        self.assertEqual([answer.status_code for answer in opened], FULL)
        return opened[:4]


class SessionManagerGuardTest(SessionCapTestCase):
    def test_the_server_does_not_start_when_the_sdk_lacks_a_name_the_cap_needs(self):
        build = StreamableHTTPSessionManager.__init__

        def without(name):
            def built(manager, *args, **kwargs):
                build(manager, *args, **kwargs)
                delattr(manager, name)

            return patch.object(StreamableHTTPSessionManager, "__init__", built)

        async def start():
            async with self.serving():
                self.fail("the server started without its session cap")

        for name in ("_session_owners", "_session_creation_lock"):
            with (
                self.subTest(name),
                without(name),
                self.assertRaisesRegex(RuntimeError, f"^Incompatible MCP {name}$"),
            ):
                asyncio.run(start())
        admit = StreamableHTTPSessionManager._admit_session
        del StreamableHTTPSessionManager._admit_session
        try:
            with self.assertRaisesRegex(RuntimeError, "^Incompatible MCP _admit_session$"):
                asyncio.run(start())
        finally:
            StreamableHTTPSessionManager._admit_session = admit

    def test_the_refusal_to_start_names_the_sdk_part_that_does_not_fit(self):
        build = StreamableHTTPSessionManager.__init__

        async def asynchronous(_requestor):
            """An admission that the cap would have to await."""

        async def start():
            async with self.serving():
                self.fail("the server started without its session cap")

        for name, part, message in (
            ("_session_creation_lock", object(), "Incompatible MCP _session_creation_lock"),
            ("_session_owners", [], "Incompatible MCP _session_owners"),
            ("_admit_session", lambda: None, "Incompatible MCP _admit_session"),
            ("_admit_session", asynchronous, "Expected synchronous MCP _admit_session"),
        ):

            def built(manager, *args, name=name, part=part, **kwargs):
                build(manager, *args, **kwargs)
                setattr(manager, name, part)

            with (
                self.subTest(message),
                patch.object(StreamableHTTPSessionManager, "__init__", built),
                self.assertRaises(RuntimeError) as refused,
            ):
                asyncio.run(start())
            self.assertEqual(str(refused.exception), message)

    def test_the_server_does_not_start_when_the_sdk_lock_cannot_hold_an_async_block(self):
        build = StreamableHTTPSessionManager.__init__

        async def step(_lock, *_):
            """One half of the asynchronous context manager protocol."""

        async def start():
            async with self.serving():
                self.fail("the server started without its session cap")

        for half in ("__aenter__", "__aexit__"):

            def built(manager, *args, half=half, **kwargs):
                build(manager, *args, **kwargs)
                manager._session_creation_lock = type("HalfLock", (), {half: step})()

            with (
                self.subTest(only=half),
                patch.object(StreamableHTTPSessionManager, "__init__", built),
                self.assertRaisesRegex(RuntimeError, "_session_creation_lock"),
            ):
                asyncio.run(start())

    def test_concurrent_opens_cannot_pass_the_cap_together(self):
        async def scenario():
            async with self.serving() as client:
                return await asyncio.gather(*(open_session(client, OWNER) for _ in range(12)))

        statuses = [answer.status_code for answer in asyncio.run(scenario())]
        self.assertEqual(sorted(statuses), [200] * 4 + [503] * 8)

    def test_a_session_counts_while_it_is_still_opening(self):
        async def scenario():
            answering, let_go = asyncio.Event(), asyncio.Event()

            def held(app):
                async def serve(scope, receive, send):
                    slow = (b"x-slow", b"1") in scope.get("headers", [])

                    async def report(message):
                        if slow:
                            answering.set()
                            await let_go.wait()
                        await send(message)

                    await app(scope, receive, report)

                return serve

            async with self.serving(held) as client:
                for _ in range(3):
                    self.assertEqual((await open_session(client, OWNER)).status_code, 200)
                client.headers["x-slow"] = "1"
                last = asyncio.create_task(open_session(client, OWNER))
                try:
                    await asyncio.wait_for(answering.wait(), 10)
                    del client.headers["x-slow"]
                    beyond = await open_session(client, OWNER)
                finally:
                    let_go.set()
                return (await last).status_code, beyond.status_code

        self.assertEqual(asyncio.run(scenario()), (200, 503))

    def test_every_way_a_session_can_end_gives_its_place_back(self):
        async def deleted(client, session):
            headers = session_headers(OWNER, session)
            self.assertEqual((await client.delete("/mcp", headers=headers)).status_code, 200)

        async def expired(client, session):
            # The SDK moves this same deadline when the last request of a session ends.
            scope = client.manager._server_instances[session].idle_scope
            scope.deadline = anyio.current_time()
            await anyio.wait_all_tasks_blocked()

        async def scenario(end):
            async with self.serving() as client:
                sessions = await self.fill(client)
                await end(client, sessions[1].headers["mcp-session-id"])
                gone = await in_session(client, sessions[1], OWNER)
                self.assertEqual(gone.status_code, 404)
                answers = [await open_session(client, OWNER) for _ in range(2)]
                self.assertEqual([answer.status_code for answer in answers], [200, 503])

        for end in (deleted, expired):
            with self.subTest(end.__name__):
                asyncio.run(scenario(end))

    def test_a_request_that_opens_no_session_takes_no_place(self):
        async def scenario():
            async with self.serving() as client:
                for _ in range(6):
                    # Without a session only an initialize request can succeed.
                    failed = await client.post(
                        "/mcp",
                        headers=session_headers(OWNER),
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    )
                    self.assertEqual(failed.status_code, 400)
                await self.fill(client)

        asyncio.run(scenario())

    def test_failed_open_after_owner_registration_returns_capacity(self):
        async def scenario():
            def drop_reply(app):
                async def serve(scope, receive, send):
                    drop = (b"x-drop-opening", b"1") in scope.get("headers", [])

                    async def report(message):
                        nonlocal drop
                        if drop and message["type"] == "http.response.start":
                            self.assertEqual(message["status"], 200)
                            opening = dict(message["headers"])[b"mcp-session-id"].decode()
                            self.assertIn(opening, client.manager._session_owners)
                            drop = False  # Do not intercept the framework's fallback response.
                            raise ConnectionError("opening reply was not delivered")
                        await send(message)

                    await app(scope, receive, report)

                return serve

            async with self.serving(drop_reply) as client:
                first = [await open_session(client, OWNER) for _ in range(3)]
                self.assertEqual([answer.status_code for answer in first], [200, 200, 200])
                client.headers["x-drop-opening"] = "1"
                try:
                    failed = await open_session(client, OWNER)
                finally:
                    del client.headers["x-drop-opening"]
                self.assertEqual(failed.status_code, 500)

                replacement = await open_session(client, OWNER)
                beyond = await open_session(client, OWNER)
                self.assertEqual((replacement.status_code, beyond.status_code), (200, 503))

        asyncio.run(scenario())

    def test_a_stopped_application_leaves_no_session_behind(self):
        async def scenario():
            async with self.serving() as stopped:
                await self.fill(stopped)
                manager = stopped.manager
                self.assertEqual(len(manager._session_owners), 4)
            # The stopped manager itself: a new application would start with an empty one.
            return manager._session_owners, manager._server_instances

        self.assertEqual(asyncio.run(scenario()), ({}, {}))


class SessionCapTest(SessionCapTestCase):
    def test_configured_session_limit_refuses_the_next_open_for_that_principal(self):
        self.restarted(PILOT_RATES, **GOVERNED, NCI_SIP_HTTP_MAX_SESSIONS_PER_PRINCIPAL="2")

        async def scenario():
            async with self.serving() as client:
                tokens = (OWNER, OWNER, OWNER, "bob/lab/desk/1")
                return [(await open_session(client, token)).status_code for token in tokens]

        self.assertEqual(asyncio.run(scenario()), [200, 200, 503, 200])

    def test_the_fifth_session_is_refused_and_the_open_ones_go_on(self):
        async def scenario():
            async with self.serving() as client:
                for opened in await self.fill(client):
                    answer = await in_session(client, opened, OWNER)
                    self.assertEqual((answer.status_code, answer.json()["result"]), (200, {}))

        asyncio.run(scenario())

    def test_the_cap_follows_the_verified_principal_not_the_token(self):
        async def scenario():
            async with self.serving() as client:
                await self.fill(client)
                renewed = await open_session(client, "ada/lab/desk/2")
                self.assertEqual(renewed.status_code, 503)
                for other in ("bob/lab/desk/1", "ada/clinic/desk/1", "ada/lab/phone/1"):
                    with self.subTest(other):
                        await self.fill(client, other)

        asyncio.run(scenario())

    def test_trusted_local_and_stateless_serving_have_no_cap(self):
        async def scenario(settings, token):
            async with serving(settings, self.context) as client:
                return [(await open_session(client, token)).status_code for _ in range(6)]

        governed = self.configured(PILOT_RATES, **GOVERNED)
        stateless = self.configured(PILOT_RATES, **GOVERNED, NCI_SIP_HTTP_SESSIONS="stateless")
        for settings, token, expected in (
            (governed, OWNER, [200] * 4 + [503] * 2),
            (stateless, OWNER, [200] * 6),
            (self.configured(), None, [200] * 6),
        ):
            with self.subTest(sessions=settings.http_sessions, mode=settings.http_auth_mode):
                self.assertEqual(asyncio.run(scenario(settings, token)), expected)
