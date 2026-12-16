"""Caller-visible refused redirects, exercised through MCP without live traffic."""

import json
import os
from dataclasses import replace
from email.message import Message
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from fakes import Reply, ServerTestCase, captured, records
from nci_sip_mcp.context import Context
from test_server import ServerFixture


class RedirectErrorTest(ServerFixture, ServerTestCase):
    def upstream(self, origin):
        self.settings = replace(
            self.settings,
            cadsr_base_url=origin,
            cadsr_ftp_url=origin,
            evs_base_url=origin,
            evs_fhir_base_url=origin,
            ssis_sparql_url=origin,
            cadsr_credential="fixture-user:fixture-password",
        )
        self.context = Context(self.settings, embedding_provider=self.context.embedding_provider)

    def assert_redirect_error(self, result, surface, status, **detail):
        failed, envelope = result
        self.assertTrue(failed)
        self.assertEqual(envelope["error"]["code"], "upstream_unavailable")
        self.assertEqual(
            envelope["error"]["details"],
            {"surface": surface, "status": status, "attempts": 1, **detail},
        )

    @patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
    def test_cadsr_match_refuses_the_redirect_without_replay_or_disclosure(self):
        receiver = self.serve()
        location = f"{receiver.url}/private-path?private-query=yes#private-fragment"
        response = Reply(307, headers={"Location": location, "Retry-After": "0"})
        server = self.serve(response)
        self.upstream(server.url)

        with captured() as stream:
            result = self.call("match_data_elements", entities=[{"name": "Height"}])

        self.assertEqual(len(server.seen), 1)
        self.assertEqual(len(server.bodies), 1)
        self.assertEqual(receiver.seen, [])
        (completion,) = records(stream)
        self.assertEqual(completion["outboundRequests"], 1)
        transcript = json.dumps(result) + stream.getvalue()
        for secret in ("private-path", "private-query", "private-fragment"):
            self.assertNotIn(secret, transcript)
        self.assert_redirect_error(result, "cadsr", 307, redirectTarget="different_origin")

    def redirect_to(self, origin, location=None):
        self.upstream(origin)
        headers = Message()
        if location is not None:
            headers["Location"] = location

        # Standard ports and non-loopback hosts are symbolic here. The real opener runs
        # in the loopback tests; this response enters HttpClient with the actual request URL.
        def redirected(request, _timeout):
            raise HTTPError(request.full_url, 302, "redirect refused", headers, BytesIO())

        with patch("nci_sip_mcp.http_client._open", side_effect=redirected):
            return self.call("resolve_registry_release")

    def test_cadsr_redirect_compares_only_the_resolved_origins(self):
        secure = "https://registry.invalid"
        cases = (
            (secure, "../other?a=b#anchor", "same_origin"),
            (secure, "https://registry.invalid:443/other", "same_origin"),
            ("http://registry.invalid:80", "http://registry.invalid/other", "same_origin"),
            (secure, "http://registry.invalid:443/other", "different_origin"),
            (secure, "https://registry.invalid:444/other", "different_origin"),
            (secure, "//other.invalid/other", "different_origin"),
            (secure, "https://REGISTRY.INVALID/other", "same_origin"),
            ("https://xn--bcher-kva.invalid", "https://bücher.invalid/other", "same_origin"),
            ("https://[2001:db8::1]", "https://[2001:0DB8:0:0:0:0:0:1]:443/a", "same_origin"),
        )
        for origin, target, expected in cases:
            with self.subTest(origin=origin, target=target):
                result = self.redirect_to(origin, target)
                self.assert_redirect_error(result, "cadsr", 302, redirectTarget=expected)

    def test_cadsr_redirect_distinguishes_absent_and_unusable_location(self):
        origin = "https://registry.invalid"
        self.assert_redirect_error(self.redirect_to(origin), "cadsr", 302)
        for target in (
            "",
            "https:/registry.invalid/path",
            "https://registry.invalid:65536/path",
            "https://[::1]suffix/path",
            "https://registry.invalid/malformed%2",
            "https://registry.invalid/white space",
            "ftp://registry.invalid/path",
            "https://user@registry.invalid/path",
        ):
            with self.subTest(target=target):
                result = self.redirect_to(origin, target)
                self.assert_redirect_error(result, "cadsr", 302, withheld=["redirectTarget"])

    @patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
    def test_duplicate_location_fields_are_withheld_without_selecting_one(self):
        response = Reply(302, headers={"Location": "/first-private", "location": "/second-private"})
        server = self.serve(response)
        self.upstream(server.url)

        with captured() as stream:
            result = self.call("list_contexts")

        (completion,) = records(stream)
        self.assertEqual(completion.get("withheld"), ["redirectTarget"])
        transcript = json.dumps(result) + stream.getvalue()
        self.assertNotIn("first-private", transcript)
        self.assertNotIn("second-private", transcript)
        self.assert_redirect_error(result, "cadsr", 302, withheld=["redirectTarget"])

    @patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
    def test_evs_and_ssis_redirects_keep_status_only_details(self):
        response = Reply(302, headers={"Location": "/do-not-follow"})
        for surface, tool, arguments in (
            ("evs", "resolve_release", {"terminology": "ncit"}),
            ("ssis_sparql", "find_data_elements_for_concept", {"conceptCode": "C3262"}),
        ):
            with self.subTest(surface=surface):
                self.upstream(self.serve(response).url)
                result = self.call(tool, **arguments)
                self.assert_redirect_error(result, surface, 302)
