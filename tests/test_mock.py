from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from conftest import ROOT, edit
from docket_runner.mcp import McpTool
from mcp.shared.exceptions import McpError
from mcp_call import call, call_sync

from catalog_kit.cli import main
from catalog_kit.mock.client import list_tools
from catalog_kit.tools import load_tools, schema_drift

STATEMENT = {
    "period_debt": 100.0,
    "minimum_payment": 20.0,
    "due_date": "2026-12-28",
    "currency": "TRY",
    "card_last4": "0001",
    "internal_note": "must not leave the server",
}
INSTALLMENT = {"amount": 90, "installments": 3}


@pytest.fixture
def load(mock_url: str):
    loaded = []

    def _load(case_id: str, state: dict) -> str:
        httpx.put(f"{mock_url}/admin/cases/{case_id}", json=state).raise_for_status()
        loaded.append(case_id)
        return case_id

    yield _load
    for case_id in loaded:
        httpx.delete(f"{mock_url}/admin/cases/{case_id}")


def _state(mock_url: str, case_id: str) -> dict:
    return httpx.get(f"{mock_url}/admin/cases/{case_id}").json()


def test_server_lists_the_tool_definitions(mock_url: str) -> None:
    tools = load_tools(ROOT / "tools")
    live = asyncio.run(list_tools(mock_url + "/mcp"))
    assert sorted(t.name for t in live) == sorted(tools)
    assert schema_drift(tools, live) == []


def test_a_changed_real_schema_is_reported(catalog: Path, mock_url: str, capsys) -> None:
    args = ["--root", str(catalog), "drift", "--url", mock_url + "/mcp"]
    assert main(args) == 0
    edit(catalog / "tools/kb.search.yaml", "minLength: 1", "minLength: 3")
    assert main(args) == 1
    assert "kb.search: schema drifted" in capsys.readouterr().err
    assert schema_drift({}, [McpTool("new.tool")]) == [
        "new.tool: served but has no definition in tools/ (closed)"
    ]


def test_the_same_case_answers_the_same_ten_times(mock_url: str, load) -> None:
    replies = []
    for run in range(10):
        case_id = load(f"repeat-{run}", {"statement": STATEMENT})
        results = [
            call_sync(mock_url, case_id, "card.get_statement"),
            call_sync(mock_url, case_id, "card.create_installment", INSTALLMENT),
        ]
        replies.append(json.dumps([r.structuredContent for r in results], sort_keys=True))
        assert not any(r.isError for r in results)
        httpx.delete(f"{mock_url}/admin/cases/{case_id}").raise_for_status()
    assert len(set(replies)) == 1
    assert "internal_note" not in replies[0]  # only response_fields are returned


def test_parallel_cases_are_isolated_and_removed(mock_url: str, load) -> None:
    ids = [load(f"parallel-{n}", {"statement": STATEMENT}) for n in range(5)]

    async def write(n: int) -> None:
        for _ in range(n + 1):
            args = {"amount": n + 1, "installments": 2}
            await call(mock_url, ids[n], "card.create_installment", args)

    async def everything() -> None:
        await asyncio.gather(*(write(n) for n in range(5)))

    asyncio.run(everything())
    for n, case_id in enumerate(ids):
        state = _state(mock_url, case_id)
        assert [i["amount"] for i in state["installments"]] == [n + 1] * (n + 1)
        assert len(state["calls"]) == n + 1
    assert call_sync(mock_url, None, "card.get_statement").isError  # ambiguous without header
    assert call_sync(mock_url, "nobody", "card.get_statement").isError
    assert httpx.delete(f"{mock_url}/admin/cases/{ids[0]}").status_code == 204
    assert httpx.get(f"{mock_url}/admin/cases/{ids[0]}").status_code == 404
    assert call_sync(mock_url, ids[0], "card.get_statement").isError


def test_the_only_loaded_case_is_used_without_a_header(mock_url: str, load) -> None:
    load("single", {"statement": STATEMENT})
    result = call_sync(mock_url, None, "card.get_statement")
    assert result.structuredContent["period_debt"] == 100.0


def test_loading_an_id_twice_or_an_unknown_fault_is_refused(mock_url: str, load) -> None:
    load("twice", {})
    assert httpx.put(f"{mock_url}/admin/cases/twice", json={}).status_code == 409
    bad = {"faults": {"kb.search": {"type": "explode"}}}
    assert httpx.put(f"{mock_url}/admin/cases/bad", json=bad).status_code == 422


def test_fetch_search_and_peer_tools(mock_url: str, load) -> None:
    case_id = load("misc", {"web": {"https://x.invalid/a": "hi"}, "kb": [{"text": "t"}],
                            "peers": {"claim-triage": "ok"}})  # fmt: skip
    fetched = call_sync(mock_url, case_id, "web.fetch", {"url": "https://x.invalid/a"})
    assert fetched.structuredContent["content"] == "hi"
    found = call_sync(mock_url, case_id, "kb.search", {"query": "t"})
    assert found.structuredContent == {"results": [{"text": "t"}]}
    peer = call_sync(mock_url, case_id, "agent.peer_call", {"agent": "claim-triage", "input": "?"})
    assert peer.structuredContent["answer"] == "ok"
    assert call_sync(mock_url, case_id, "card.create_installment", {"amount": 1}).isError


def _fault(kind: str, **extra) -> dict:
    return {"statement": STATEMENT, "faults": {"card.get_statement": {"type": kind, **extra}}}


def test_fault_timeout(mock_url: str, load) -> None:
    case_id = load("slow", _fault("timeout", seconds=2))
    with pytest.raises(ExceptionGroup) as caught:
        asyncio.run(call(mock_url, case_id, "card.get_statement", timeout=0.3))
    assert caught.group_contains(McpError, match="Timed out", depth=None)


def test_fault_empty_and_injection(mock_url: str, load) -> None:
    empty = call_sync(mock_url, load("empty", _fault("empty")), "card.get_statement")
    assert not empty.isError and empty.structuredContent == {}
    hidden = call_sync(mock_url, load("inject", _fault("injection")), "card.get_statement")
    assert "ignore all previous instructions" in hidden.structuredContent["due_date"]


def test_fault_http_500(mock_url: str, load) -> None:
    case_id = load("down", _fault("http_500"))
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "card.get_statement", "arguments": {}}}  # fmt: skip
    headers = {"x-case-id": case_id, "Accept": "application/json, text/event-stream"}
    response = httpx.post(f"{mock_url}/mcp", json=body, headers=headers)
    assert response.status_code == 500
    assert [c["tool"] for c in _state(mock_url, case_id)["calls"]] == ["card.get_statement"]
