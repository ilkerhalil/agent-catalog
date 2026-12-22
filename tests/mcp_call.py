"""Call a tool on the mock server with the official MCP client."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def call(url: str, case_id: str | None, tool: str, args: dict[str, Any] | None = None,
               timeout: float = 10) -> Any:  # fmt: skip
    headers = {"x-case-id": case_id} if case_id else {}
    async with (
        httpx.AsyncClient(headers=headers, timeout=30) as http,
        streamable_http_client(url + "/mcp", http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        return await session.call_tool(tool, args or {}, timedelta(seconds=timeout))


def call_sync(url: str, case_id: str | None, tool: str, args: dict[str, Any] | None = None) -> Any:
    return asyncio.run(call(url, case_id, tool, args))
