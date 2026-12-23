"""tools/<name>.yaml: loading, validation and the schema drift check."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from platform_contracts import ContractError, validate

from .scan import scan_secrets

if TYPE_CHECKING:  # the `pipeline` extra
    from docket_runner.mcp import McpTool

Tool = dict[str, Any]


class CatalogError(ValueError):
    """Invalid catalog content. Every problem is listed, one per line."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def read_yaml(path: Path, label: str) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise CatalogError([f"{label}: not valid YAML: {exc}"]) from exc


def load_tools(tools_dir: str | Path) -> dict[str, Tool]:
    tools: dict[str, Tool] = {}
    problems: list[str] = []
    for path in sorted(Path(tools_dir).glob("*.yaml")):
        label = f"tools/{path.name}"
        problems += scan_secrets(path, label)
        tool = read_yaml(path, label)
        try:
            validate("tool", tool)
            Draft202012Validator.check_schema(tool["input_schema"])
        except (ContractError, SchemaError) as exc:
            problems.append(f"{label}: {exc}")
            continue
        if tool["name"] != path.stem:
            problems.append(f"{label}: name '{tool['name']}' must equal the file name")
        tools[tool["name"]] = tool
    if problems:
        raise CatalogError(problems)
    return tools


def schema_hash(name: str, description: str, input_schema: dict[str, Any]) -> str:
    """docket's rule, so the value can be compared with the registry's tool catalog."""
    from docket_runner.mcp import McpTool

    return McpTool(name, description, input_schema).schema_hash


def schema_drift(tools: dict[str, Tool], live: list[McpTool]) -> list[str]:
    """Differences between the definitions here and what a real server lists.

    Only tools the server actually serves can be checked; a server rarely serves all of them.
    """
    problems = []
    for served in live:
        tool = tools.get(served.name)
        if tool is None:
            problems.append(f"{served.name}: served but has no definition in tools/ (closed)")
        elif (
            schema_hash(tool["name"], tool["description"], tool["input_schema"])
            != served.schema_hash
        ):
            problems.append(f"{served.name}: schema drifted from tools/{served.name}.yaml")
    return problems
