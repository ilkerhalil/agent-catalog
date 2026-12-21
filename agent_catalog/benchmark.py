"""AgentTeam baseline comparison: same golden cases, same pass criteria."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class BenchmarkError(ValueError):
    pass


def compare_results(ours: dict[str, bool], baseline: dict[str, bool]) -> dict[str, Any]:
    """Compare two {case_id: passed} maps; no-worse means rate >= and no baseline-pass regression."""
    if not ours and not baseline:
        raise BenchmarkError("no cases to compare")
    missing = sorted(set(ours) - set(baseline))
    if missing:
        raise BenchmarkError("baseline is missing cases: " + ", ".join(missing))
    extra = sorted(set(baseline) - set(ours))
    common = sorted(set(ours) & set(baseline))
    ours_rate = sum(bool(ours[k]) for k in common) / max(len(common), 1)
    base_rate = sum(bool(baseline[k]) for k in common) / max(len(common), 1)
    regressions = [k for k in common if baseline[k] and not ours[k]]
    improvements = [k for k in common if ours[k] and not baseline[k]]
    no_worse = ours_rate >= base_rate and not regressions
    return {
        "cases": len(common),
        "ours_passed": sum(bool(ours[k]) for k in common),
        "baseline_passed": sum(bool(baseline[k]) for k in common),
        "ours_rate": round(ours_rate, 4),
        "baseline_rate": round(base_rate, 4),
        "delta": round(ours_rate - base_rate, 4),
        "regressions": regressions,
        "improvements": improvements,
        "baseline_only_cases": extra,
        "no_worse_than_agentteam": no_worse,
    }


def load_baseline(path: str | Path) -> dict[str, bool]:
    """Read AgentTeam results: JSON array/objects or JSONL, each `{case_id|id, passed|success}`."""
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        raise BenchmarkError("empty baseline")
    items: list[Any]
    try:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("results"), dict):
            return {str(k): bool(v) for k, v in data["results"].items()}
        items = data.get("cases", data.get("results", [])) if isinstance(data, dict) else data
    except json.JSONDecodeError:
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    if not isinstance(items, list):
        raise BenchmarkError("baseline must be a JSON array/object or JSONL")
    out: dict[str, bool] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        case_id = str(item.get("case_id") or item.get("id") or "")
        if not case_id:
            continue
        out[case_id] = bool(item.get("passed", item.get("success", False)))
    if not out:
        raise BenchmarkError("baseline has no usable case results")
    return out
