"""List the tools of a real MCP server, for the drift check."""

from __future__ import annotations

from docket_runner.mcp import McpTool
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def list_tools(url: str) -> list[McpTool]:
    async with (
        streamable_http_client(url) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        listed = (await session.list_tools()).tools
    return [McpTool(t.name, t.description or "", t.inputSchema) for t in listed]
