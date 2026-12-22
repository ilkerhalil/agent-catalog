"""AgentTeam JSON export -> a package skeleton in the current layout (CAT-09 extends this).

Input: {name, owner, purpose?, prompt, model?, risk_level?, tools?, skills: [{name, content}],
allowed_callers?, evals?: [{input, expected}]}. Owner, risk, budget and the test set must be
reviewed by hand; the checks start as a PII filter plus the expected text of each case.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

NAME = re.compile(r"[a-z][a-z0-9-]{2,62}")


def _name(value: Any, kind: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError(f"invalid {kind} name: {value!r}")
    return value


def _yaml(data: Any) -> str:
    return str(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def convert(export: dict[str, Any], root: str | Path, *, tenant: str) -> Path:
    name = _name(export.get("name"), "agent")
    if not str(export.get("prompt") or "").strip():
        raise ValueError("prompt is required")
    agent = Path(root) / "agents" / name
    evals = Path(root) / "evals" / name
    if agent.exists() or evals.exists():
        raise ValueError(f"already exists: {name}")
    skills = {_name(s.get("name"), "skill"): str(s.get("content", "")) for s in export["skills"]}
    spec = {
        "agent": name,
        "version": "0.1.0",
        "owner": export.get("owner") or "migrated-team",
        "tenant": tenant,
        "purpose": export.get("purpose") or "Migrated from AgentTeam",
        "type": "md",
        "engine": "langgraph",
        "model": export.get("model") or "kurum-ici-llm@2026-09",
        "tools": export.get("tools") or [],
        "skills": list(skills),
        "risk_level": export.get("risk_level", 0),
        "data_scopes": [],
        "budget_usd_per_run": 0.05,
        "limits": {"max_seconds": 600, "max_steps": 20},
        "allowed_callers": export.get("allowed_callers") or ["platform-api"],
        "fallback": "insan kuyruğu",
        "evals": {"suite": f"{name}-v1", "min_success_rate": 0.9},
    }
    agent.mkdir(parents=True)
    evals.mkdir(parents=True)
    (agent / "agent.yaml").write_text(_yaml(spec), encoding="utf-8")
    (agent / "prompt.md").write_text(export["prompt"].strip() + "\n", encoding="utf-8")
    for skill, content in skills.items():
        (agent / "skills" / skill).mkdir(parents=True)
        (agent / "skills" / skill / "SKILL.md").write_text(content + "\n", encoding="utf-8")
    cases, checks = [], {}
    for number, case in enumerate(export.get("evals") or [], start=1):
        case_id = f"case-{number:03d}"
        cases.append({"id": case_id, "input": {"text": case["input"]}, "tags": ["migrated"]})
        if case.get("expected"):
            expected = {"any": [str(case["expected"])]}
            checks[case_id] = [{"type": "fields", "values": [expected]}]
    lines = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases)
    (evals / "cases.jsonl").write_text(lines, encoding="utf-8")
    body = {"defaults": [{"type": "forbidden", "pii": True}], "cases": checks}
    (evals / "checks.yaml").write_text(_yaml(body), encoding="utf-8")
    return agent
