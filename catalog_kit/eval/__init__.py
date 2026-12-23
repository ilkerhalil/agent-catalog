"""docket-evalkit target: `--target catalog_kit.eval:run`.

A case runs in the agent's real box (box.py). Environment: MOCK_URL (mock tool server),
EVAL_PACKAGE_PATH, EVAL_LLM_BASE_URL, EVAL_LLM_KEY, EVAL_BOX_IMAGE, EVAL_MODEL_PRICES.
EVAL_EXECUTOR="module:factory" replaces the executor (tests). EVAL_PACKAGE_DIGEST makes a run
of any other package fail. EVAL_OTLP_ENDPOINT keeps the traces of the cases.
"""

from __future__ import annotations

import importlib
import json
import os
import threading
import uuid
from functools import lru_cache
from typing import Any

import httpx

from .checks import Run, failed_checks
from .executor import AgentExecutor

_LOCK = threading.Lock()


@lru_cache
def _executor(spec: str, agent: str, package: str, digest: str) -> AgentExecutor:
    if not spec:
        # Needs the pipeline extra; platform-api uses the checks without it.
        from .box import BoxExecutor

        return BoxExecutor.from_env()
    module, _, factory = spec.partition(":")
    executor: AgentExecutor = getattr(importlib.import_module(module), factory)()
    return executor


def run(case: Any) -> dict[str, Any]:
    names = ("EVAL_EXECUTOR", "EVAL_AGENT", "EVAL_PACKAGE_PATH", "EVAL_PACKAGE_DIGEST")
    with _LOCK:  # cases run in parallel and must share one executor
        executor = _executor(*(os.environ.get(name, "") for name in names))
    case_id = f"{case.id}.{uuid.uuid4().hex[:8]}"
    with httpx.Client(base_url=os.environ["MOCK_URL"], timeout=30) as mock:
        url = f"/admin/cases/{case_id}"
        mock.put(url, json=case.expected["state"]).raise_for_status()
        try:
            outcome = executor.run(case_id, case.input, case.expected["approval"])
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
        question = case.input.get("text") or json.dumps(case.input, ensure_ascii=False)
        checked = Run(outcome.output, state, outcome.approvals, question)
        failures += failed_checks(case.expected["checks"], checked)
    return {
        "passed": not failures,
        "output": {
            "answer": outcome.output,
            "tool_calls": [call["tool"] for call in state["calls"]],
            "approvals": outcome.approvals,
            "cost_usd": outcome.cost_usd,
        },
        "error": "failed checks: " + "; ".join(failures) if failures else None,
        "trace_id": outcome.trace_id,
        "cost_usd": outcome.cost_usd,
        "failed_checks": failures,
    }
