"""First layer of live eval: code rules on every finished run, and a random sample.

The sample is drawn by run id alone, whatever the rules say, so it also holds runs the rules
missed. What it selects goes to the next layer (a judge or a person); no content is written.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from typing import Any

import httpx
from platform_contracts import TERMINAL

from .eval.checks import Run, check_definition_problems, failed_checks
from .failure import PAGE, run_pages
from .package import Package
from .tools import CatalogError, read_yaml

# Checks that need only the answer; live runs have no mock state.
ANSWER_CHECKS = ("forbidden", "schema", "fields")


def live_rules(package: Package) -> list[dict[str, Any]]:
    """evals/<agent>/live.yaml, a list of checks. Without it: no personal data, and the
    output schema when the agent has one."""
    path = package.path.parents[1] / "evals" / package.name / "live.yaml"
    schema = package.spec.get("output_schema")
    if path.is_file():
        rules = read_yaml(path, "live.yaml") or []
    else:
        rules = [{"type": "forbidden", "pii": True}] + ([{"type": "schema"}] if schema else [])
    problems = []
    for rule in rules:
        problems += check_definition_problems(rule, schema)
        if isinstance(rule, dict) and rule.get("type") not in ANSWER_CHECKS:
            problems.append(f"live.yaml: only {ANSWER_CHECKS} work on live runs: {rule}")
    if problems:
        raise CatalogError([f"{package.name}: {p}" for p in problems])
    return [{"schema": schema, **r} if r["type"] == "schema" else r for r in rules]


def sampled(run_id: str, seed: str, rate: float) -> bool:
    digest = hashlib.sha256(f"{seed}:{run_id}".encode()).digest()
    return int.from_bytes(digest[:8]) < rate * 2**64


def finished_runs(client: httpx.Client, agent: str, since: str) -> Iterator[dict[str, Any]]:
    params: dict[str, str | int] = {"agent": agent, "created_from": since, "limit": PAGE}
    return (run for run in run_pages(client, params) if run["status"] in TERMINAL)


def select(
    runs: Iterable[dict[str, Any]], rules: list[dict[str, Any]], *, seed: str, rate: float
) -> tuple[int, list[dict[str, Any]]]:
    """(number of runs seen, the runs a rule flagged or the sample drew)."""
    total, selected = 0, []
    for run in runs:
        total += 1
        flags: list[str] = []
        if run["status"] == "completed":
            answer = Run(run.get("result"), {"calls": []})
            # The name of the rule only: its message could quote the answer.
            flags = [f.split(":", 1)[0] for f in failed_checks(rules, answer)]
        elif run["status"] == "failed":
            flags = ["status_failed"]
        drawn = sampled(run["run_id"], seed, rate)
        if flags or drawn:
            record = {"run_id": run["run_id"], "version": run["version"]}
            selected.append(record | {"rules": flags, "sampled": drawn})
    return total, selected
