"""The common skill test: does the skill act when it should, and stay silent when it should not?

evals/skills/<skill>.yaml names what shows that the skill acted (`tools` it calls, `phrases` it
answers with) and inputs that should and should not make it act. Every agent that uses the skill
gets these cases in its own test set.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..package import Package
from ..scan import scan_secrets
from ..tools import read_yaml

KEYS = {"tools", "phrases", "fires", "silent"}


def _marker_checks(spec: dict[str, Any], fires: bool) -> list[dict[str, Any]]:
    kind = "tool_called" if fires else "tool_not_called"
    checks: list[dict[str, Any]] = [{"type": kind, "tool": t} for t in spec.get("tools", [])]
    if phrases := spec.get("phrases"):
        checks.append(
            {"type": "fields", "values": [{"any": phrases}]}
            if fires
            else {"type": "forbidden", "phrases": phrases}
        )
    return checks


def _problem(spec: Any) -> str | None:
    if not isinstance(spec, dict) or set(spec) - KEYS:
        return f"only {sorted(KEYS)} are allowed"
    if not (spec.get("tools") or spec.get("phrases")):
        return "needs 'tools' or 'phrases': what shows that the skill acted"
    for key in ("fires", "silent"):
        cases = spec.get(key)
        if not isinstance(cases, list) or not cases:
            return f"needs at least one case under '{key}'"
        for case in cases:
            if not isinstance(case, dict) or not isinstance(case.get("input"), dict):
                return f"every case under '{key}' needs an object 'input'"
    return None


def skill_cases(
    package: Package, evals_dir: Path, defaults: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """(dataset rows, problems) for the skills the package lists."""
    rows, problems = [], []
    for skill in package.spec["skills"]:
        name = f"skills/{skill}.yaml"
        path = evals_dir / name
        if not path.is_file():
            problems.append(f"missing file: evals/{name} (the test of the skill)")
            continue
        problems += scan_secrets(path, name)
        spec = read_yaml(path, name)
        if problem := _problem(spec):
            problems.append(f"{name}: {problem}")
            continue
        for key in ("fires", "silent"):
            for number, case in enumerate(spec[key], start=1):
                rows.append(
                    {
                        "id": f"skill.{skill}.{key}-{number}",
                        "suite": f"skill-{skill}",
                        "input": case["input"],
                        "expected": {
                            "state": case.get("state", {}),
                            "approval": "approve",
                            "checks": defaults + _marker_checks(spec, key == "fires"),
                        },
                        "tags": ["skill", key],
                    }
                )
    return rows, problems
