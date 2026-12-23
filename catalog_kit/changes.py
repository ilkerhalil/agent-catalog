"""Which agents a diff touches, so that CI runs the tests of exactly those."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import yaml

from .digest import listed_skills

# A change here can change any agent's result.
EVERY_AGENT = ("tools/", "catalog_kit/", "uv.lock", "pyproject.toml")


def _uses_skill(folder: Path, skill: str) -> bool:
    spec = yaml.safe_load((folder / "agent.yaml").read_text(encoding="utf-8"))
    return skill in listed_skills(spec)


def _uses_judge(evals: Path, judge: str) -> bool:
    checks = evals / "checks.yaml"
    return checks.is_file() and f"judge: {judge}" in checks.read_text(encoding="utf-8")


def changed_agents(root: Path, paths: Iterable[str]) -> set[str]:
    """`paths` are relative to the catalog folder."""
    agents = {p.name for p in (root / "agents").iterdir() if (p / "agent.yaml").is_file()}
    changed: set[str] = set()
    for path in paths:
        parts = path.split("/")
        skill = None
        if path.startswith(EVERY_AGENT):
            return agents
        if parts[:2] == ["evals", "skills"] and len(parts) == 3:
            skill = parts[2].removesuffix(".yaml")
        elif parts[0] == "skills" and len(parts) > 2:
            skill = parts[1]
        elif parts[0] in ("agents", "evals") and len(parts) > 2:
            changed.add(parts[1])
        elif parts[0] == "judges" and len(parts) == 2:
            judge = parts[1].split(".")[0]
            changed |= {a for a in agents if _uses_judge(root / "evals" / a, judge)}
        if skill:
            changed |= {a for a in agents if _uses_skill(root / "agents" / a, skill)}
    return changed & agents
