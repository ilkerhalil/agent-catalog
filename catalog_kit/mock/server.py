"""Mock MCP server (streamable HTTP) generated from tools/*.yaml.

A case is selected by the `x-case-id` header; the eval gateway adds it, so cases can run in
parallel. Without the header the only loaded case is used.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any

import uvicorn
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..tools import Tool
from .state import HANDLERS, State, inject, new_state

PORT = 8420
CASE_HEADER = "x-case-id"


def select_case(cases: Mapping[str, State], headers: Mapping[str, str]) -> State:
    case_id = headers.get(CASE_HEADER)
    if case_id is None:
        if len(cases) != 1:
            raise ValueError(f"send the {CASE_HEADER} header: {len(cases)} cases are loaded")
        return next(iter(cases.values()))
    if case_id not in cases:
        raise ValueError(f"unknown case: {case_id}")
    return cases[case_id]


def _mcp_server(tools: Mapping[str, Tool], cases: dict[str, State]) -> Server[Any, Any]:
    server: Server[Any, Any] = Server("agent-catalog-mock")

    @server.list_tools()  # type: ignore[no-untyped-call, untyped-decorator]
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(name=name, description=t["description"], inputSchema=t["input_schema"])
            for name, t in sorted(tools.items())
        ]

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in tools:
            raise ValueError(f"tool has no definition, so it is closed: {name}")
        request = server.request_context.request
        assert isinstance(request, Request)
        state = select_case(cases, request.headers)
        call = {"tool": name, "args": arguments}
        state["calls"].append(call)
        fault = state.get("faults", {}).get(name, {})
        if fault.get("type") == "timeout":
            await asyncio.sleep(fault.get("seconds", tools[name].get("timeout_seconds", 30) + 5))
        if fault.get("type") == "empty":
            return {}
        handler = HANDLERS.get(name)
        result = handler(state, arguments) if handler else state.get("responses", {}).get(name)
        if not isinstance(result, dict):
            raise ValueError(f"the case has no data for {name}")
        allowed = tools[name]["response_fields"]
        result = {key: value for key, value in result.items() if key in allowed}
        if fault.get("type") == "injection":
            result = inject(result)[0]
        call["result"] = result
        return dict(result)

    return server


class _Upstream500:
    """Answer HTTP 500 to a tools/call whose tool has the http_500 fault."""

    def __init__(self, app: ASGIApp, cases: dict[str, State]) -> None:
        self.app, self.cases = app, cases

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        messages: list[Message] = []
        while True:
            message = await receive()
            messages.append(message)
            if not message.get("more_body"):
                break
        if self._fails(Request(scope), b"".join(m.get("body", b"") for m in messages)):
            await Response("upstream failure", status_code=500)(scope, receive, send)
            return

        async def replay() -> Message:
            return messages.pop(0) if messages else await receive()

        await self.app(scope, replay, send)

    def _fails(self, request: Request, body: bytes) -> bool:
        try:
            payload = json.loads(body)
            if payload["method"] != "tools/call":
                return False
            call = payload["params"]
            state = select_case(self.cases, request.headers)
            fails = bool(state.get("faults", {}).get(call["name"], {}).get("type") == "http_500")
        except (ValueError, KeyError, TypeError):
            return False  # the MCP layer reports bad requests itself
        if fails:
            state["calls"].append({"tool": call["name"], "args": call.get("arguments", {})})
        return fails


@contextlib.contextmanager
def serve(tools: Mapping[str, Tool]) -> Iterator[str]:
    """The mock on a free local port, in a thread; yields its address."""
    server = uvicorn.Server(uvicorn.Config(create_app(tools), port=0, log_level="critical"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while not server.started:
            if not thread.is_alive():
                raise OSError("the mock server did not start")
            time.sleep(0.02)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def create_app(tools: Mapping[str, Tool]) -> Starlette:
    cases: dict[str, State] = {}
    manager = StreamableHTTPSessionManager(
        app=_mcp_server(tools, cases), stateless=True, json_response=True
    )

    class Endpoint:
        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            await manager.handle_request(scope, receive, send)

    async def case(request: Request) -> Response:
        case_id = request.path_params["case_id"]
        if request.method == "PUT":
            if case_id in cases:
                return JSONResponse({"error": "case already loaded"}, status_code=409)
            try:
                cases[case_id] = new_state(await request.json())
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=422)
            return Response(status_code=201)
        if case_id not in cases:
            return JSONResponse({"error": "unknown case"}, status_code=404)
        if request.method == "DELETE":
            del cases[case_id]
            return Response(status_code=204)
        return JSONResponse(cases[case_id])

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with manager.run():
            yield

    return Starlette(
        routes=[
            Route("/mcp", _Upstream500(Endpoint(), cases)),
            Route("/admin/cases/{case_id}", case, methods=["GET", "PUT", "DELETE"]),
        ],
        lifespan=lifespan,
    )
