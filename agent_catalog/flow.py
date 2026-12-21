"""Load and validate a package's optional `flow.yaml`.

A flow is a small acyclic state machine over agent stages. A stage runs one
agent or a `parallel` fan-out of branches; branches run concurrently and the
stage succeeds only when every branch succeeds.

    name: claim-flow
    max_steps: 4
    start: triage            # optional, defaults to the first step
    steps:
      - id: triage
        agent: claim-triage
        input: "{{input}}"    # supports {{input}}, {{prev}}, {{steps.<id>}}
        on_success: taksit
        on_failure: end
      - id: fanout
        parallel:
          - id: a
            agent: claim-triage
            input: "{{input}}"
          - id: b
            agent: claim-taksit
            input: "{{input}}"
        on_success: merge

Parallel branch ids are template/result keys (`{{steps.a}}`). `on_success` /
`on_failure` default to `end`; `end` is a sentinel. Every stage's agent must be
an existing package and belong to the same owner team as the flow package.
Cycles are rejected at load time, and the runtime enforces `max_steps` as a
second guard (parallel branches count individually).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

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


def _step_id(value: Any, source: str, what: str) -> str:
    if not isinstance(value, str) or not value or value == END:
        raise FlowError(f"{source}: {what} must be a non-empty string other than 'end'")
    return value


def _input_template(value: Any, source: str, step_id: str) -> str:
    if not isinstance(value, str):
        raise FlowError(f"{source}: step {step_id!r} input must be a string")
    return value


def _task_count(steps: list[dict[str, Any]]) -> int:
    return sum(len(step["parallel"]) if step.get("parallel") else 1 for step in steps)


def flow_agents(flow: dict[str, Any]) -> Iterator[str]:
    """Yield every agent package referenced by a validated flow."""
    for step in flow["steps"]:
        if step.get("parallel"):
            for branch in step["parallel"]:
                yield branch["agent"]
        else:
            yield step["agent"]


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
    top_ids: set[str] = set()
    all_ids: set[str] = set()
    for raw in raw_steps:
        if not isinstance(raw, dict):
            raise FlowError(f"{source}: every step must be a mapping")
        step_id = _step_id(raw.get("id"), source, "step id")
        if step_id in all_ids:
            raise FlowError(f"{source}: duplicate step id: {step_id}")
        top_ids.add(step_id)
        all_ids.add(step_id)
        if "parallel" in raw:
            if "agent" in raw or "input" in raw:
                raise FlowError(f"{source}: step {step_id!r} cannot mix parallel with agent/input")
            raw_branches = raw.get("parallel")
            if not isinstance(raw_branches, list) or not raw_branches:
                raise FlowError(f"{source}: step {step_id!r} parallel must be a non-empty list")
            branches: list[dict[str, Any]] = []
            for branch in raw_branches:
                if not isinstance(branch, dict):
                    raise FlowError(f"{source}: step {step_id!r} every parallel branch must be a mapping")
                branch_id = _step_id(branch.get("id"), source, "parallel branch id")
                if branch_id in all_ids:
                    raise FlowError(f"{source}: duplicate step id: {branch_id}")
                agent = branch.get("agent")
                if not isinstance(agent, str) or not agent:
                    raise FlowError(f"{source}: branch {branch_id!r} needs an agent")
                all_ids.add(branch_id)
                branches.append({
                    "id": branch_id,
                    "agent": agent,
                    "input": _input_template(branch.get("input", "{{input}}"), source, branch_id),
                })
            steps.append({
                "id": step_id,
                "agent": None,
                "input": None,
                "parallel": branches,
                "on_success": _transition(raw, "on_success"),
                "on_failure": _transition(raw, "on_failure"),
            })
            continue
        agent = raw.get("agent")
        if not isinstance(agent, str) or not agent:
            raise FlowError(f"{source}: step {step_id!r} needs an agent")
        steps.append({
            "id": step_id,
            "agent": agent,
            "input": _input_template(raw.get("input", "{{input}}"), source, step_id),
            "on_success": _transition(raw, "on_success"),
            "on_failure": _transition(raw, "on_failure"),
        })

    for step in steps:
        for key in ("on_success", "on_failure"):
            target = step[key]
            if target != END and target not in top_ids:
                raise FlowError(f"{source}: step {step['id']!r} {key} points to unknown step {target!r}")
        agents = [b["agent"] for b in step["parallel"]] if step.get("parallel") else [step["agent"]]
        for agent in agents:
            try:
                load_package(agents_dir, agent)
            except PackageError as exc:
                raise FlowError(f"{source}: step {step['id']!r} agent {agent!r}: {exc}") from exc

    start = data.get("start", steps[0]["id"])
    if not isinstance(start, str) or start not in top_ids:
        raise FlowError(f"{source}: start must name a step")
    max_steps = data.get("max_steps", max(_task_count(steps), 1))
    if not isinstance(max_steps, int) or isinstance(max_steps, bool) or not 1 <= max_steps <= MAX_STEPS_LIMIT:
        raise FlowError(f"{source}: max_steps must be an integer in 1..{MAX_STEPS_LIMIT}")

    # Reject cycles: a flow is a DAG of top-level stages; loops at runtime are an error.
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


def _attach(flow: dict[str, Any], agents_dir: str | Path, holder: str, source: str) -> dict[str, Any]:
    package = load_package(agents_dir, holder)
    owners = {load_package(agents_dir, agent)["owner"] for agent in flow_agents(flow)}
    if owners != {package["owner"]}:
        raise FlowError(
            f"{source}: all step agents must belong to owner {package['owner']!r}, got {sorted(owners)}"
        )
    flow.update({
        "entry_agent": holder,
        "owner": package["owner"],
        "package_digest": package["package_digest"],
        "flow_digest": package["package_digest"],
    })
    return flow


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
        return _attach(flow, agents_dir, agent, source=f"{agent}/flow.yaml")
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
            flows.append(_attach(flow, agents_dir, agent, source=f"{agent}/flow.yaml"))
    return sorted(flows, key=lambda f: f["name"])
