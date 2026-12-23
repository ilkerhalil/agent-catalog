"""evals/<agent>/cases.jsonl + checks.yaml -> one docket-evalkit dataset.

The checks and the start state of the fake systems go into `expected`, so the dataset hash in
the signed evidence covers them and the agent, which only receives `input`, never sees them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..judges import usable_judge
from ..package import Package
from ..scan import scan_secrets
from ..tools import CatalogError, read_yaml
from .checks import check_definition_problems
from .skills import skill_cases

CASE_KEYS = {"id", "input", "state", "suite", "tags", "approval"}
CASE_KEYS |= {"expected_answer", "invented_data"}  # of a case drafted from a run
DECISIONS = ("approve", "deny")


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
            or case.get("approval", "approve") not in DECISIONS
        ):
            raise CatalogError(
                [f"{path.name}:{number}: a case needs 'id', an object 'input' and only {CASE_KEYS}"]
            )
        cases.append(case)
    return cases


def build_dataset(package: Package, evals_dir: str | Path) -> list[dict[str, Any]]:
    folder = Path(evals_dir) / package.name
    judges_dir = Path(evals_dir).parent / "judges"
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
        if "expected_answer" in case:  # a draft made from a failed run
            if not str(case["expected_answer"]).strip():
                problems.append(f"case {case['id']}: a person must write 'expected_answer'")
            if case.get("invented_data") is not True:
                problems.append(
                    f"case {case['id']}: replace the run's texts with invented ones, then set"
                    " 'invented_data' to true"
                )
            if not per_case.get(case["id"]):
                problems.append(f"case {case['id']}: add checks for the expected answer")
        for check in own:
            problems += [
                f"case {case['id']}: {p}"
                for p in check_definition_problems(check, package.spec.get("output_schema"))
            ]
        for number, check in enumerate(own):
            if isinstance(check, dict) and check.get("type") == "judge" and "judge" in check:
                try:
                    judge = usable_judge(judges_dir, str(check["judge"]))
                except CatalogError as exc:
                    problems += [f"case {case['id']}: {p}" for p in exc.problems]
                else:
                    # In the dataset, so the signed evidence covers the judge's prompt and model.
                    own[number] = {**check, "definition": judge.definition}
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
                "expected": {
                    "state": case.get("state", {}),
                    "approval": case.get("approval", "approve"),
                    "checks": own,
                },
                "tags": case.get("tags", []),
            }
        )
    skill_rows, skill_problems = skill_cases(package, Path(evals_dir), defaults)
    rows += skill_rows
    problems += skill_problems
    suites = {row["suite"] for row in rows}
    for required in package.spec["evals"].get("must_pass", []):
        if required not in suites:
            problems.append(f"agent.yaml requires suite '{required}' but no case is in it")
    if problems:
        raise CatalogError([f"{package.name}: {p}" for p in problems])
    return rows
