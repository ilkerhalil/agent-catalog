"""Eval export and docket manifest helpers for catalog packages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def export_evals(package: dict[str, Any], out: str | Path, suite: str = "regression-core") -> Path:
    """Write the golden cases as docket-evalkit JSONL (one case per line)."""
    path = Path(out)
    lines = []
    for case in package.get("evals") or []:
        text = case.get("input")
        if not isinstance(text, str) or not text:
            raise ValueError(f"case {case.get('id')!r} has no input text")
        record = {
            "id": str(case["id"]),
            "suite": suite,
            "input": {"text": text},
            "expected": {
                "contains": list(case.get("expect_contains") or []),
                "not_contains": list(case.get("must_not_contain") or []),
            },
        }
        lines.append(json.dumps(record, ensure_ascii=False))
    if not lines:
        raise ValueError("package has no eval cases")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def docket_manifest(
    package: dict[str, Any],
    *,
    tenant: str = "denizbank",
    eval_suite: str = "claim-triage-v1",
    min_success_rate: float = 0.9,
    must_pass: list[str] | None = None,
    max_latency_p95_ms: int = 2500,
) -> dict[str, Any]:
    """Build a docket AgentManifest from a catalog package (stage-1 mapping)."""
    budget = float(package.get("budget_usd") or 0.05)
    manifest = {
        "agent": package["agent"],
        "version": package["version"],
        "owner": package["owner"],
        "tenant": tenant,
        "purpose": package.get("purpose") or f"{package['agent']} agent",
        "model_policy": {
            "primary": package["model"],
            "budget_usd_per_task": budget if budget > 0 else 0.05,
            "max_latency_p95_ms": max_latency_p95_ms,
        },
        "tools": list(package["tools"]),
        # docket's skill catalogue stores names (claim-read), not versioned refs; the
        # exact skill content is locked separately by package_digest.
        "skills": [s["name"] for s in package.get("skills", [])],
        "data_scopes": list(package.get("data_scopes") or ["cards:read", "claims:read"]),
        "evals": {
            "suite": eval_suite,
            "min_success_rate": min_success_rate,
            "must_pass": list(must_pass or ["regression-core"]),
        },
        "content_digest": package["package_digest"],
        "skill_digests": {s["name"]: s["digest"] for s in package.get("skills", [])},
        "human_gate": package.get("human_gate") or "yazma işlemleri ve risk >= 2 araçlar insan onayı ister",
        "sla": {"availability": 99.5, "fallback": "insan kuyruğu"},
        "allowed_callers": list(package["allowed_callers"]),
    }
    if package.get("pilot_groups"):
        manifest["pilot_groups"] = list(package["pilot_groups"])
    if package.get("retirement"):
        manifest["retirement"] = package["retirement"]
    return manifest
