"""Load and validate a package's optional `flow.yaml`.

A flow is a small acyclic state machine over agent steps:

    name: claim-flow
    max_steps: 4
    start: triage            # optional, defaults to the first step
    steps:
      - id: triage
        agent: claim-triage
        input: "{{input}}"    # supports {{input}}, {{prev}}, {{steps.<id>}}
        on_success: taksit
        on_failure: end

`on_success` / `on_failure` default to `end`; `end` is a sentinel. Every step's
agent must be an existing package. Cycles are rejected at load time, and the
runtime enforces `max_steps` as a second guard.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .package import PackageError, list_packages, load_package

END = "end"
MAX_STEPS_LIMIT = 16


class FlowError(ValueError):
    """Invalid or missing flow definition."""


def _transition(step: dict[str, Any], key: str) -> str:
    value = step.get(key, END)
    if not isinstance(value, str) or not value:
        raise FlowError(f"step {step.get('id')!r}: {key} must be a step id or 'end'")
    return value


def validate_flow(data: Any, agents_dir: str | Path, source: str = "flow.yaml") -> dict[str, Any]:
    if not isinstance(data, dict):
        raise FlowError(f"{source}: flow must be a mapping")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise FlowError(f"{source}: flow needs a non-empty name")
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise FlowError(f"{source}: flow needs a non-empty steps list")

    steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_steps:
        if not isinstance(raw, dict):
            raise FlowError(f"{source}: every step must be a mapping")
        step_id, agent = raw.get("id"), raw.get("agent")
        if not isinstance(step_id, str) or not step_id or step_id == END:
            raise FlowError(f"{source}: step id must be a non-empty string other than 'end'")
        if step_id in seen:
            raise FlowError(f"{source}: duplicate step id: {step_id}")
        if not isinstance(agent, str) or not agent:
            raise FlowError(f"{source}: step {step_id!r} needs an agent")
        seen.add(step_id)
        input_template = raw.get("input", "{{input}}")
        if not isinstance(input_template, str):
            raise FlowError(f"{source}: step {step_id!r} input must be a string")
        steps.append({
            "id": step_id,
            "agent": agent,
            "input": input_template,
            "on_success": _transition(raw, "on_success"),
            "on_failure": _transition(raw, "on_failure"),
        })

    for step in steps:
        for key in ("on_success", "on_failure"):
            target = step[key]
            if target != END and target not in seen:
                raise FlowError(f"{source}: step {step['id']!r} {key} points to unknown step {target!r}")
        try:
            load_package(agents_dir, step["agent"])
        except PackageError as exc:
            raise FlowError(f"{source}: step {step['id']!r} agent {step['agent']!r}: {exc}") from exc

    start = data.get("start", steps[0]["id"])
    if not isinstance(start, str) or start not in seen:
        raise FlowError(f"{source}: start must name a step")
    max_steps = data.get("max_steps", max(len(steps), 1))
    if not isinstance(max_steps, int) or isinstance(max_steps, bool) or not 1 <= max_steps <= MAX_STEPS_LIMIT:
        raise FlowError(f"{source}: max_steps must be an integer in 1..{MAX_STEPS_LIMIT}")

    # Reject cycles: a flow is a DAG of steps; loops at runtime are an error.
    state: dict[str, int] = {}

    def visit(step_id: str) -> None:
        if state.get(step_id) == 1:
            raise FlowError(f"{source}: flow contains a cycle at step {step_id!r}")
        if state.get(step_id) == 2:
            return
        state[step_id] = 1
        step = next(s for s in steps if s["id"] == step_id)
        for key in ("on_success", "on_failure"):
            target = step[key]
            if target != END:
                visit(target)
        state[step_id] = 2

    visit(start)
    return {"name": name.strip(), "start": start, "max_steps": max_steps, "steps": steps}


def load_flow(agents_dir: str | Path, flow_name: str) -> dict[str, Any]:
    """Find a flow by its declared name (or its package/agent name) and validate it."""
    for agent in list_packages(agents_dir):
        path = Path(agents_dir) / agent / "flow.yaml"
        if not path.is_file():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise FlowError(f"{agent}/flow.yaml: invalid YAML: {exc}") from exc
        if not isinstance(data, dict):
            continue
        declared = str(data.get("name") or agent)
        if declared != flow_name and agent != flow_name:
            continue
        flow = validate_flow(data, agents_dir, source=f"{agent}/flow.yaml")
        package = load_package(agents_dir, agent)
        flow.update({
            "entry_agent": agent,
            "owner": package["owner"],
            "package_digest": package["package_digest"],
            "flow_digest": package["package_digest"],
        })
        return flow
    raise FlowError(f"unknown flow: {flow_name}")


def list_flows(agents_dir: str | Path) -> list[dict[str, Any]]:
    flows: list[dict[str, Any]] = []
    for agent in list_packages(agents_dir):
        path = Path(agents_dir) / agent / "flow.yaml"
        if not path.is_file():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise FlowError(f"{agent}/flow.yaml: invalid YAML: {exc}") from exc
        if isinstance(data, dict):
            flow = validate_flow(data, agents_dir, source=f"{agent}/flow.yaml")
            package = load_package(agents_dir, agent)
            flow.update({"entry_agent": agent, "owner": package["owner"], "package_digest": package["package_digest"]})
            flows.append(flow)
    return sorted(flows, key=lambda f: f["name"])
