"""The documented ways to turn compact mode on, its examples and its measured size, all run."""

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from mcp.client import Client

from fakes import concept
from test_server import ServerFixture, isolated_admission

ROOT = Path(__file__).parents[1]
QUICKSTART = (ROOT / "QUICKSTART.md").read_text(encoding="utf-8")
GUIDE = QUICKSTART.split("\n### Compact tool mode\n", 1)[1].split("\n### ", 1)[0]
COMPACT = ["call_tool", "search_tools"]
PROGRAM = "from nci_sip_mcp.cli import main; raise SystemExit(main())"


@contextmanager
def running(arguments, settings, **options):
    """The real server program with only these settings, stopped at the end."""
    with tempfile.TemporaryDirectory() as directory:
        process = subprocess.Popen(  # noqa: S603 - this Python with documented arguments
            [sys.executable, "-c", PROGRAM, *arguments],
            env={"PATH": os.environ["PATH"]} | settings | {"NCI_SIP_DATA_DIR": directory},
            stderr=subprocess.DEVNULL,
            **options,
        )
        try:
            yield process
        finally:
            process.terminate()
            process.communicate(timeout=30)


def listed_over_stdio(arguments, settings):
    """The line with which the server answers `tools/list`."""
    client = {"name": "measure", "version": "1"}
    start = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": client}
    with running(arguments, settings, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:

        def send(**message):
            process.stdin.write(json.dumps({"jsonrpc": "2.0"} | message).encode() + b"\n")
            process.stdin.flush()

        send(id=1, method="initialize", params=start)
        process.stdout.readline()
        send(method="notifications/initialized")
        send(id=2, method="tools/list")
        return process.stdout.readline()


def without_output_schemas(tools):
    kept = [{name: tool[name] for name in ("name", "description", "inputSchema")} for tool in tools]
    return len(json.dumps(kept, separators=(",", ":"), ensure_ascii=False).encode())


class CompactModeDocumentsTest(unittest.TestCase):
    def test_the_client_example_turns_compact_on_and_the_sizes_are_those_stated(self):
        client_guide = QUICKSTART.split("\n### Choose a connection\n", 1)[1].split("\n## ", 1)[0]
        (example,) = re.findall(r"```json\n(.*?)\n```", client_guide, flags=re.DOTALL)
        (server,) = json.loads(example)["mcpServers"].values()
        (added,) = re.findall(r"add `([^`]+)` to `env`", client_guide)
        number = r"([\d,]+)"
        whole = re.search(
            rf"was {number} bytes in typed mode\s\({number} tools\) and {number} bytes in "
            rf"compact mode \({number} tools\)",
            GUIDE,
        )
        inputs = re.search(rf"input schemas alone were {number} and {number} bytes", GUIDE)
        typed_size, typed_count, compact_size, compact_count = (
            int(value.replace(",", "")) for value in whole.groups()
        )
        typed_inputs, compact_inputs = (int(value.replace(",", "")) for value in inputs.groups())
        for settings, count, size, input_size in (
            ({}, typed_count, typed_size, typed_inputs),
            (json.loads("{" + added + "}"), compact_count, compact_size, compact_inputs),
        ):
            with self.subTest(settings):
                line = listed_over_stdio(server["args"], server["env"] | settings)
                tools = json.loads(line)["result"]["tools"]
                self.assertEqual(len(tools), count)
                # Measured again when descriptions have grown or shrunk by a tenth.
                self.assertAlmostEqual(len(line), size, delta=size / 10)
                self.assertAlmostEqual(
                    without_output_schemas(tools), input_size, delta=input_size / 10
                )
                if settings:
                    self.assertEqual(sorted(tool["name"] for tool in tools), COMPACT)

    def test_the_setting_of_the_http_and_container_guides_turns_compact_on(self):
        async def names(port):
            async with Client(f"http://127.0.0.1:{port}/mcp") as client:
                return sorted(tool.name for tool in (await client.list_tools()).tools)

        for guide in ("deployment", "container"):
            text = (ROOT / f"docs/{guide}.md").read_text(encoding="utf-8")
            (setting,) = re.findall(r"`(NCI_SIP_MCP_TOOL_MODE=[^`]+)`", text)
            name, value = setting.split("=")
            # The socket listens before the server starts, so the client's first call waits for it.
            with self.subTest(guide), socket.create_server(("127.0.0.1", 0)) as listener:
                port = listener.getsockname()[1]
                settings = {
                    name: value,
                    "NCI_SIP_HTTP_PORT": str(port),
                    "NCI_SIP_HTTP_FD": str(listener.fileno()),
                }
                with running(
                    ["serve", "--transport", "streamable-http"],
                    settings,
                    pass_fds=(listener.fileno(),),
                    stdout=subprocess.DEVNULL,
                ):
                    self.assertEqual(asyncio.run(names(port)), COMPACT)


class CompactExamplesTest(ServerFixture):
    def test_the_documented_calls_find_describe_and_run_a_tool(self):
        self.enterContext(isolated_admission())
        self.settings = replace(self.settings, mcp_tool_mode="compact")
        self.evs.concepts["C4817"] = concept("C4817", "Ewing Sarcoma", active=True)
        query, call = (json.loads(text) for text in re.findall(r"`(\{[^`]+\})`", GUIDE))
        (detail,) = re.findall(r'`("detail":"[^`]+)`', GUIDE)

        async def follow(client):
            found = await client.call_tool("search_tools", query)
            schema = {"query": call["name"]} | json.loads("{" + detail + "}")
            return (
                found,
                await client.call_tool("search_tools", schema),
                await client.call_tool("call_tool", call),
            )

        found, described, result = self.session(follow)
        self.assertIn(call["name"], [row["name"] for row in found.structured_content["results"]])
        (row,) = described.structured_content["results"]
        self.assertLessEqual(set(call["arguments"]), set(row["inputSchema"]["properties"]))
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(result.structured_content["code"], call["arguments"]["code"])


if __name__ == "__main__":
    unittest.main()
