from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from conftest import AGENTS, ROOT, edit
from langchain_core.messages import AIMessage, HumanMessage

from catalog_kit.cli import main
from catalog_kit.manifest import docket_manifest
from catalog_kit.package import load_package
from catalog_kit.tools import CatalogError, load_tools


def test_md_and_code_examples_validate(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--root", str(ROOT), "validate"]) == 0
    out = capsys.readouterr().out
    assert all(f"ok {name} " in out for name in AGENTS)
    assert (
        load_package(ROOT / "agents/statement-summary", load_tools(ROOT / "tools")).spec["type"]
        == "code"
    )


def _wrong_folder(agents: Path) -> str:
    shutil.move(agents / "claim-triage", agents / "claim-other")
    return "claim-other"


def _missing_skill(agents: Path) -> str:
    shutil.rmtree(agents / "claim-triage/skills/claim-read")
    return "claim-triage"


def _unknown_tool(agents: Path) -> str:
    edit(agents / "claim-triage/agent.yaml", "- kb.search", "- kb.delete")
    return "claim-triage"


def _code_without_file(agents: Path) -> str:
    (agents / "statement-summary/agent.py").unlink()
    return "statement-summary"


def _secret(agents: Path) -> str:
    with (agents / "claim-triage/prompt.md").open("a") as prompt:
        prompt.write("password = hunter2hunter2\n")
    return "claim-triage"


def _schema(agents: Path) -> str:
    edit(agents / "claim-triage/agent.yaml", "engine: langgraph", "engine: autogen\nextra: 1")
    return "claim-triage"


def _remote_reference(agents: Path) -> str:
    schema = 'input_schema: {type: object, properties: {text: {$ref: "https://x.example/s"}}}'
    edit(agents / "claim-triage/agent.yaml", "engine: langgraph", f"engine: langgraph\n{schema}")
    return "claim-triage"


BROKEN = {
    _remote_reference: "docket refuses the manifest",
    _wrong_folder: "agent 'claim-triage' must equal the folder name 'claim-other'",
    _missing_skill: "missing file: skills/claim-read/SKILL.md",
    _unknown_tool: "tool 'kb.delete' has no definition in tools/",
    _code_without_file: "missing file: agent.py (type is 'code')",
    _secret: "prompt.md:11: possible hard-coded credential",
    _schema: "'autogen' is not one of",
}


@pytest.mark.parametrize("breaks", BROKEN, ids=lambda f: f.__name__.strip("_"))
def test_broken_package_is_refused_with_a_clear_message(
    catalog: Path, breaks, capsys: pytest.CaptureFixture[str]
) -> None:
    name = breaks(catalog / "agents")
    assert main(["--root", str(catalog), "validate", name]) == 1
    error = capsys.readouterr().err
    assert BROKEN[breaks] in error
    assert "hunter2" not in error


@pytest.mark.parametrize(
    ("path", "content", "message"),
    [
        ("notes.txt", "x", "unexpected file in package: notes.txt"),
        ("skills/extra/SKILL.md", "x", "skills/extra is not listed"),
        ("agent.py", "x = 1", "agent.py is only allowed when type is 'code'"),
        ("prompt.md", "", "missing file: prompt.md"),
    ],
)
def test_stray_and_empty_files(catalog: Path, path: str, content: str, message: str) -> None:
    target = catalog / "agents/claim-triage" / path
    target.parent.mkdir(exist_ok=True)
    target.write_text(content)
    with pytest.raises(CatalogError, match=message):
        load_package(catalog / "agents/claim-triage", load_tools(catalog / "tools"))


def test_symlink_is_refused(catalog: Path) -> None:
    (catalog / "agents/claim-triage/skills/claim-read/link.md").symlink_to("/etc/hostname")
    with pytest.raises(CatalogError, match="symlinks are not allowed"):
        load_package(catalog / "agents/claim-triage", load_tools(catalog / "tools"))


def test_code_agent_must_define_build_graph(catalog: Path) -> None:
    edit(catalog / "agents/statement-summary/agent.py", "def build_graph", "def make_graph")
    with pytest.raises(CatalogError, match="must define build_graph"):
        load_package(catalog / "agents/statement-summary", load_tools(catalog / "tools"))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("name: kb.search", "name: kb.find", "must equal the file name"),
        ("kind: read", "kind: write", "summary_template"),
        ("type: object", "type: nothing", "not valid under any"),
    ],
)
def test_bad_tool_definition(catalog: Path, old: str, new: str, message: str) -> None:
    edit(catalog / "tools/kb.search.yaml", old, new)
    with pytest.raises(CatalogError, match=message):
        load_tools(catalog / "tools")


def test_manifest_maps_the_package_fields() -> None:
    package = load_package(ROOT / "agents/claim-taksit", load_tools(ROOT / "tools"))
    manifest = docket_manifest(package).model_dump(mode="json", exclude_none=True)
    assert manifest["package_digest"] == package.digest
    assert manifest["model_policy"] == {
        "primary": "kurum-ici-llm@2026-09",
        "budget_usd_per_task": 0.05,
        "max_latency_p95_ms": 120000,
    }
    assert manifest["sla"]["fallback"] == "insan kuyruğu"
    assert manifest["evals"]["suite"] == "claim-taksit-v1"
    assert manifest["limits"] == {"max_seconds": 120, "max_steps": 10}
    assert "input_schema" not in manifest
    assert manifest["human_gate"] and manifest["tenant"] == "kartlar"


class _ScriptedModel:
    def __init__(self) -> None:
        self.replies = [
            AIMessage("", tool_calls=[{"name": "get_statement", "args": {}, "id": "1"}]),
            AIMessage("Borcunuz 5 TL."),
        ]

    def bind_tools(self, tools: list) -> _ScriptedModel:
        return self

    def invoke(self, messages: list) -> AIMessage:
        return self.replies.pop(0)


def test_code_example_graph_runs_a_tool_and_answers() -> None:
    from runpy import run_path
    from types import SimpleNamespace

    from langchain_core.tools import tool

    called = []

    @tool
    def get_statement() -> str:
        """statement"""
        called.append(True)
        return "5 TL"

    build = run_path(str(ROOT / "agents/statement-summary/agent.py"))["build_graph"]
    graph = build(SimpleNamespace(model=_ScriptedModel(), tools=[get_statement]))
    state = graph.invoke({"messages": [HumanMessage("özet")]})
    assert called and state["messages"][-1].content == "Borcunuz 5 TL."
