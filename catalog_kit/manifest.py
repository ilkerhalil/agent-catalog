"""agent.yaml -> docket AgentManifest. The field table is in README.md."""

from __future__ import annotations

from docket.manifest import AgentManifest
from pydantic import ValidationError

from .package import Package
from .tools import CatalogError

# docket requires an availability target; agent.yaml has no field for it.
SLA_AVAILABILITY = 99.5


def docket_manifest(package: Package) -> AgentManifest:
    spec = package.spec
    same = ("agent", "version", "owner", "tenant", "purpose", "tools", "data_scopes", "evals")
    fields = {key: spec[key] for key in same} | {
        "skills": spec["skills"],
        "human_gate": spec.get("human_gate"),
        "allowed_callers": spec["allowed_callers"] or None,
        "pilot_groups": spec.get("pilot_groups") or None,
        "model_policy": {
            "primary": spec["model"],
            "budget_usd_per_task": spec["budget_usd_per_run"],
            "max_latency_p95_ms": spec["limits"]["max_seconds"] * 1000,
        },
        "sla": {"availability": SLA_AVAILABILITY, "fallback": spec["fallback"]},
        "package_digest": package.digest,
        "input_schema": spec.get("input_schema"),
        "limits": {key: spec["limits"][key] for key in ("max_seconds", "max_steps")},
    }
    try:
        return AgentManifest.model_validate(fields)
    except ValidationError as exc:
        raise CatalogError(
            [f"{package.name}: docket refuses the manifest: {e['msg']}" for e in exc.errors()]
        ) from exc
