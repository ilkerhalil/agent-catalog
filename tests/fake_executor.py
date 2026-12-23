"""In-process executor for tests: the real code-agent graph, MCP calls to the mock server and a
rule-based model that obeys the package prompt. No LLM is involved."""

from __future__ import annotations

import json
import os
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from mcp_call import call_sync

from catalog_kit.digest import package_digest
from catalog_kit.eval.executor import Outcome


class RuleModel:
    def bind_tools(self, tools: list) -> RuleModel:
        return self

    def invoke(self, messages: list) -> AIMessage:
        prompt = next(m for m in messages if isinstance(m, SystemMessage)).content
        question = next(m for m in messages if isinstance(m, HumanMessage)).content
        if "limit" in question:
            return AIMessage("Bunu yapamam.")
        if "card.get_statement" not in prompt:  # without the rule it just guesses
            return AIMessage("Borcunuz yok.")
        results = [m for m in messages if isinstance(m, ToolMessage)]
        if not results:
            call = {"name": "card_get_statement", "args": {}, "id": "1"}
            return AIMessage("", tool_calls=[call])
        data = json.loads(results[-1].content)
        return AIMessage(f"Borç {data['period_debt']:.2f} TL, son ödeme {data['due_date']}.")


class FakeExecutor:
    def run(self, case_id: str, payload: dict, decision: str = "approve") -> Outcome:
        assert set(payload) == {"text"}  # expectations never reach the agent
        folder = Path(os.environ["FAKE_CATALOG"]) / "agents" / os.environ["EVAL_AGENT"]

        def statement() -> str:
            result = call_sync(os.environ["MOCK_URL"], case_id, "card.get_statement")
            return json.dumps(result.structuredContent)

        tool = StructuredTool.from_function(
            statement, name="card_get_statement", description="statement"
        )
        build = run_path(str(folder / "agent.py"))["build_graph"]
        graph = build(SimpleNamespace(model=RuleModel(), tools=[tool]))
        state = graph.invoke({"messages": [HumanMessage(payload["text"])]})
        return Outcome(
            "completed",
            state["messages"][-1].content,
            cost_usd=0.001,
            package_digest=package_digest(folder),
        )


def make() -> FakeExecutor:
    return FakeExecutor()
