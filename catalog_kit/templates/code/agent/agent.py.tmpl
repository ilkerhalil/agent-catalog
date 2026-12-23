"""Code agent example. The runtime supplies ctx.model and ctx.tools."""

from pathlib import Path

from langchain_core.messages import SystemMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition


def build_graph(ctx):
    model = ctx.model.bind_tools(ctx.tools)
    prompt = SystemMessage((Path(__file__).parent / "prompt.md").read_text(encoding="utf-8"))

    def answer(state: MessagesState):
        return {"messages": [model.invoke([prompt, *state["messages"]])]}

    graph = StateGraph(MessagesState)
    graph.add_node("answer", answer)
    graph.add_node("tools", ToolNode(ctx.tools))
    graph.add_edge(START, "answer")
    graph.add_conditional_edges("answer", tools_condition)
    graph.add_edge("tools", "answer")
    return graph.compile()
