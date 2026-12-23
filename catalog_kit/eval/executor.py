"""How a case reaches the agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Outcome:
    status: str
    output: Any = None
    error: str | None = None
    cost_usd: float = 0.0
    package_digest: str | None = None
    trace_id: str | None = None
    approvals: list[dict[str, Any]] = field(default_factory=list)


class AgentExecutor(Protocol):
    def run(self, case_id: str, payload: dict[str, Any], decision: str) -> Outcome: ...
