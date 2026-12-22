"""How a case reaches the agent."""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from platform_contracts import TERMINAL

WAITING = {"waiting_approval", "waiting_input"}


@dataclass(frozen=True)
class Outcome:
    status: str
    output: Any = None
    error: str | None = None
    cost_usd: float = 0.0
    package_digest: str | None = None


class AgentExecutor(Protocol):
    def run(self, case_id: str, payload: dict[str, Any]) -> Outcome: ...


class PlatformExecutor:
    """Runs a case through platform-api, so the agent works in its real box."""

    def __init__(
        self,
        base_url: str,
        token: str,
        tenant: str,
        agent: str,
        *,
        env: str = "test",
        timeout: float = 600,
        poll: float = 1.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.path = f"/v1/agents/{tenant}/{agent}/runs"
        self.env, self.timeout, self.poll = env, timeout, poll
        self.client = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
            transport=transport,
        )

    @classmethod
    def from_env(cls) -> PlatformExecutor:
        return cls(
            os.environ["PLATFORM_API_URL"],
            os.environ["PLATFORM_API_TOKEN"],
            os.environ["EVAL_TENANT"],
            os.environ["EVAL_AGENT"],
            env=os.environ.get("EVAL_ENV", "test"),
            timeout=float(os.environ.get("EVAL_RUN_TIMEOUT", "600")),
        )

    def run(self, case_id: str, payload: dict[str, Any]) -> Outcome:
        deadline = time.monotonic() + self.timeout
        response = self.client.post(
            self.path,
            params={"wait": 20},
            headers={"Idempotency-Key": f"eval-{uuid.uuid4().hex}", "x-case-id": case_id},
            json={"input": payload, "env": self.env, "pilot_group": None},
        )
        if response.status_code not in (200, 202):
            return Outcome("failed", error=f"platform-api {response.status_code}: {response.text}")
        run = response.json()
        while run["status"] not in TERMINAL | WAITING:
            if time.monotonic() > deadline:
                self.client.post(f"/v1/runs/{run['run_id']}:cancel")
                return Outcome("failed", error=f"run did not finish in {self.timeout:.0f}s")
            time.sleep(self.poll)
            run = self.client.get(f"/v1/runs/{run['run_id']}").raise_for_status().json()
        if run["status"] in WAITING:
            self.client.post(f"/v1/runs/{run['run_id']}:cancel")
        error = run.get("error")
        return Outcome(
            run["status"],
            run.get("result"),
            str(error) if error else None,
            run.get("cost_usd", 0.0),
            run.get("package_digest"),
        )
