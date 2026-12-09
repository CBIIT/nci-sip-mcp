"""A deterministic MCP boundary: only the test's declared requests receive content."""

import json
import sys
from pathlib import Path

import anyio
from mcp import types
from mcp.server.lowlevel.server import Server
from mcp.server.stdio import stdio_server


async def serve(replies, requests):
    requests.write_text("")
    listings = 0

    def record(value):
        with requests.open("a") as stream:
            stream.write(json.dumps(value) + "\n")

    async def listing(_context, _params):
        nonlocal listings
        listings += 1
        descriptions = {
            row["tool"]: row.get("description", f"listing {listings}") for row in replies
        }
        return types.ListToolsResult(
            ttl_ms=60_000,
            tools=[
                types.Tool(name=name, description=description, input_schema={"type": "object"})
                for name, description in sorted(descriptions.items())
            ],
        )

    async def call(_context, params):
        record({"method": "tools/call", "name": params.name, "arguments": params.arguments})
        matches = [
            row
            for row in replies
            if row["tool"] == params.name and row["arguments"] == (params.arguments or {})
        ]
        content = (
            matches[0]["result"]
            if matches
            else {
                "error": {
                    "code": "release_mismatch",
                    "message": "Undeclared request or old release",
                }
            }
        )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(content))],
            structured_content=content,
            is_error=not matches,
        )

    async def read(_context, params):
        uri = str(params.uri)
        record({"method": "resources/read", "uri": uri})
        found = next((row["result"] for row in replies if row.get("uri") == uri), {})
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(
                    uri=params.uri, mime_type="application/json", text=json.dumps(found)
                )
            ],
            ttl_ms=60_000,
            cache_scope="public",
        )

    server = Server(
        "changing-content", on_list_tools=listing, on_call_tool=call, on_read_resource=read
    )
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    source = Path(sys.argv[1])
    anyio.run(serve, json.loads(source.read_text()), source.with_suffix(".requests"))
