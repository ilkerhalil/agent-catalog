"""Load and validate agents/<name>/."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from platform_contracts import ContractError, validate

from .digest import package_digest, package_files
from .scan import scan_secrets
from .tools import CatalogError, read_yaml

__all__ = ["Package", "load_package", "package_digest"]


@dataclass(frozen=True)
class Package:
    path: Path
    spec: dict[str, Any]
    digest: str

    @property
    def name(self) -> str:
        return str(self.spec["agent"])


def _file_problems(root: Path, spec: dict[str, Any], files: list[tuple[str, Path]]) -> list[str]:
    problems = []
    names = {name for name, _ in files}
    for name in sorted(names):
        if name not in ("agent.yaml", "prompt.md", "agent.py") and not name.startswith("skills/"):
            problems.append(f"unexpected file in package: {name}")
    prompt = root / "prompt.md"
    if "prompt.md" not in names or not prompt.read_text(encoding="utf-8").strip():
        problems.append("missing file: prompt.md")
    skills = set(spec["skills"])
    for skill in sorted(skills):
        if f"skills/{skill}/SKILL.md" not in names:
            problems.append(f"missing file: skills/{skill}/SKILL.md")
    for folder in sorted({n.split("/")[1] for n in names if n.startswith("skills/")} - skills):
        problems.append(f"skills/{folder} is not listed under 'skills' in agent.yaml")
    if spec["type"] == "code":
        problems += _code_problems(root / "agent.py")
    elif "agent.py" in names:
        problems.append("agent.py is only allowed when type is 'code'")
    return problems


def _code_problems(path: Path) -> list[str]:
    if not path.is_file():
        return ["missing file: agent.py (type is 'code')"]
    try:
        tree = ast.parse(path.read_bytes())
    except SyntaxError as exc:
        return [f"agent.py: syntax error on line {exc.lineno}"]
    if any(isinstance(n, ast.FunctionDef) and n.name == "build_graph" for n in tree.body):
        return []
    return ["agent.py must define build_graph(ctx)"]


def load_package(path: str | Path, tools: Iterable[str]) -> Package:
    """Validate one package against the known tool names; raise CatalogError listing problems."""
    root = Path(path)
    if not (root / "agent.yaml").is_file():
        raise CatalogError([f"{root.name}: missing file: agent.yaml"])
    try:
        files = package_files(root)
    except ValueError as exc:
        raise CatalogError([f"{root.name}: {exc}"]) from exc
    problems = [p for name, file in files for p in scan_secrets(file, name)]
    spec = read_yaml(root / "agent.yaml", "agent.yaml")
    try:
        validate("agent-package", spec)
    except ContractError as exc:
        problems.append(f"agent.yaml: {exc}")
    else:
        if spec["agent"] != root.name:
            problems.append(
                f"agent.yaml: agent '{spec['agent']}' must equal the folder name '{root.name}'"
            )
        for tool in sorted(set(spec["tools"]) - set(tools)):
            problems.append(f"agent.yaml: tool '{tool}' has no definition in tools/")
        problems += _file_problems(root, spec, files)
    if problems:
        raise CatalogError([f"{root.name}: {p}" for p in problems])
    return Package(root, spec, package_digest(root))
