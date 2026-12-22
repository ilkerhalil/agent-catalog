"""evals/<agent>/cases.jsonl + checks.yaml -> one docket-evalkit dataset.

The checks and the start state of the fake systems go into `expected`, so the dataset hash in
the signed evidence covers them and the agent, which only receives `input`, never sees them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..package import Package
from ..scan import scan_secrets
from ..tools import CatalogError, read_yaml
from .checks import check_definition_problems

CASE_KEYS = {"id", "input", "state", "suite", "tags"}


def _read_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CatalogError([f"{path.name}:{number}: not valid JSON: {exc.msg}"]) from exc
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("id"), str)
            or not case["id"]
            or not isinstance(case.get("input"), dict)
            or set(case) - CASE_KEYS
        ):
            raise CatalogError(
                [f"{path.name}:{number}: a case needs 'id', an object 'input' and only {CASE_KEYS}"]
            )
        cases.append(case)
    return cases


def build_dataset(package: Package, evals_dir: str | Path) -> list[dict[str, Any]]:
    folder = Path(evals_dir) / package.name
    cases_path, checks_path = folder / "cases.jsonl", folder / "checks.yaml"
    missing = [p for p in (cases_path, checks_path) if not p.is_file()]
    if missing:
        raise CatalogError(
            [f"{package.name}: missing file: evals/{package.name}/{p.name}" for p in missing]
        )
    problems = scan_secrets(cases_path, "cases.jsonl") + scan_secrets(checks_path, "checks.yaml")
    cases = _read_cases(cases_path)
    checks = read_yaml(checks_path, "checks.yaml") or {}
    defaults, per_case = checks.get("defaults") or [], checks.get("cases") or {}
    ids = [c["id"] for c in cases]
    if not ids:
        problems.append("cases.jsonl has no cases")
    problems += [f"duplicate case id: {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    problems += [f"checks.yaml: no case with id '{i}'" for i in sorted(set(per_case) - set(ids))]
    rows = []
    for case in cases:
        own = [*defaults, *(per_case.get(case["id"]) or [])]
        if not own:
            problems.append(f"case {case['id']}: no checks")
        for check in own:
            problems += [
                f"case {case['id']}: {p}"
                for p in check_definition_problems(check, package.spec.get("output_schema"))
            ]
        own = [
            {**c, "schema": package.spec.get("output_schema")}
            if isinstance(c, dict) and c.get("type") == "schema" and "schema" not in c
            else c
            for c in own
        ]
        rows.append(
            {
                "id": case["id"],
                "suite": case.get("suite", "core"),
                "input": case["input"],
                "expected": {"state": case.get("state", {}), "checks": own},
                "tags": case.get("tags", []),
            }
        )
    suites = {row["suite"] for row in rows}
    for required in package.spec["evals"].get("must_pass", []):
        if required not in suites:
            problems.append(f"agent.yaml requires suite '{required}' but no case is in it")
    if problems:
        raise CatalogError([f"{package.name}: {p}" for p in problems])
    return rows
