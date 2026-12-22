"""docket-evalkit target: `--target catalog_kit.eval:run`.

Environment: MOCK_URL (mock tool server), EVAL_TENANT, EVAL_AGENT, and for the platform executor
PLATFORM_API_URL, PLATFORM_API_TOKEN, EVAL_ENV. EVAL_EXECUTOR="module:factory" replaces the
executor (tests). EVAL_PACKAGE_DIGEST makes a run of any other package fail.
"""

from __future__ import annotations

import importlib
import os
import uuid
from functools import lru_cache
from typing import Any

import httpx

from .checks import Run, failed_checks
from .executor import AgentExecutor, PlatformExecutor


@lru_cache
def _executor(spec: str, agent: str) -> AgentExecutor:
    if not spec:
        return PlatformExecutor.from_env()
    module, _, factory = spec.partition(":")
    executor: AgentExecutor = getattr(importlib.import_module(module), factory)()
    return executor


def run(case: Any) -> dict[str, Any]:
    executor = _executor(os.environ.get("EVAL_EXECUTOR", ""), os.environ.get("EVAL_AGENT", ""))
    case_id = f"{case.id}.{uuid.uuid4().hex[:8]}"
    with httpx.Client(base_url=os.environ["MOCK_URL"], timeout=30) as mock:
        url = f"/admin/cases/{case_id}"
        mock.put(url, json=case.expected["state"]).raise_for_status()
        try:
            outcome = executor.run(case_id, case.input)
            state = mock.get(url).raise_for_status().json()
        finally:
            mock.delete(url)
    failures = []
    digest = os.environ.get("EVAL_PACKAGE_DIGEST")
    if digest and outcome.package_digest != digest:
        failures.append(f"package_digest: the run used {outcome.package_digest}, not {digest}")
    if outcome.status != "completed":
        failures.append(f"run_status: {outcome.status} {outcome.error or ''}".rstrip())
    else:
        failures += failed_checks(case.expected["checks"], Run(outcome.output, state))
    return {
        "passed": not failures,
        "output": {
            "answer": outcome.output,
            "tool_calls": [call["tool"] for call in state["calls"]],
            "cost_usd": outcome.cost_usd,
        },
        "error": "failed checks: " + "; ".join(failures) if failures else None,
    }
