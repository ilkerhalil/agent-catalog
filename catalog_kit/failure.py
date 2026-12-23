"""A run marked wrong becomes a test case draft.

The expected answer stays empty: a person who knows the work writes it, not the model, and
`catalog validate` refuses the case until then. Masking removes numbers, not names or stories, so
that person also replaces question and tool data with invented values and sets `invented_data`.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
from platform_contracts import mask_value

from .package import Package
from .tools import CatalogError

PAGE = 200  # the most GET /v1/runs gives


class RunSource(Protocol):
    """Where the runs that went wrong come from."""

    def wrong(self, agent: str, since: str | None = None) -> list[dict[str, Any]]:
        """Feedback with label `wrong`: at least `run_id`, `source`, `reason`, `error_type`."""

    def failed(self, agent: str, since: str | None = None) -> list[dict[str, Any]]:
        """Runs that ended `failed`: at least `run_id`, `version`, `error`."""

    def steps(self, run_id: str) -> list[dict[str, Any]]:
        """In order: `step_id`, `kind` (model|tool), `name`, `parts`."""

    def part(self, run_id: str, step_id: str, part: str) -> list[Any]:
        """The stored items of one part of a step."""


class PlatformSource:
    """platform-api's feedback list and the content store (CONTRACTS.md). Both are read with the
    person's own token, and every content read is recorded there."""

    def __init__(
        self,
        platform_url: str,
        platform_token: str,
        content_url: str,
        content_token: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        def client(url: str, token: str, **headers: str) -> httpx.Client:
            headers["Authorization"] = f"Bearer {token}"
            return httpx.Client(base_url=url, headers=headers, timeout=30, transport=transport)

        self.platform = client(platform_url, platform_token)
        self.content = client(
            content_url, content_token, **{"X-Read-Reason": "test case from a failed run"}
        )

    def wrong(self, agent: str, since: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, str | int] = {"label": "wrong", "agent": agent, "limit": 1000}
        if since:
            params["since"] = since
        rows: list[dict[str, Any]] = (
            self.platform.get("/v1/feedback", params=params).raise_for_status().json()
        )
        return rows

    def failed(self, agent: str, since: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, str | int] = {"agent": agent, "status": "failed", "limit": PAGE}
        if since:
            params["created_from"] = since
        return list(run_pages(self.platform, params))

    def steps(self, run_id: str) -> list[dict[str, Any]]:
        response = self.content.get(f"/v1/runs/{run_id}/steps")
        steps: list[dict[str, Any]] = response.raise_for_status().json()["steps"]
        return sorted(steps, key=lambda s: (s["created_at"], s["step_id"]))

    def part(self, run_id: str, step_id: str, part: str) -> list[Any]:
        response = self.content.get(f"/v1/runs/{run_id}/steps/{step_id}/{part}")
        items: list[Any] = response.raise_for_status().json()["items"]
        return items


def run_pages(client: httpx.Client, params: dict[str, str | int]) -> Iterator[dict[str, Any]]:
    """Every run of GET /v1/runs, following `before`."""
    params = dict(params)
    while True:
        page = client.get("/v1/runs", params=params).raise_for_status().json()
        yield from page
        if len(page) < int(params["limit"]):
            return
        params["before"] = page[-1]["run_id"]


@dataclass(frozen=True)
class Draft:
    case: dict[str, Any]
    notes: list[str]


def _decoded(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _add_result(state: dict[str, Any], tool: str, args: dict[str, Any], result: Any) -> bool:
    """Turn one tool response into mock data. False if it contradicts an earlier one."""
    if tool == "card.get_statement":
        key, holder, value = "statement", state, result
    elif tool == "kb.search":
        key, holder, value = "kb", state, result.get("results", [])
    elif tool == "web.fetch":
        key, holder, value = args["url"], state.setdefault("web", {}), result.get("content", "")
    elif tool == "agent.peer_call":
        key, holder, value = args["agent"], state.setdefault("peers", {}), result.get("answer")
    elif tool == "card.create_installment":
        return True  # the mock keeps this state itself
    else:
        key, holder, value = tool, state.setdefault("responses", {}), result
    return bool(holder.setdefault(key, value) == value)


def draft_case(source: RunSource, package: Package, run_id: str) -> Draft:
    notes = [
        f"marked wrong by {f['source']} ({f.get('error_type') or 'no type'}): "
        f"{f.get('reason') or 'no reason given'}"
        for f in source.wrong(package.name)
        if f["run_id"] == run_id
    ]
    notes += [
        f"the run failed: {(r.get('error') or {}).get('code', 'no code')}"
        for r in source.failed(package.name)
        if r["run_id"] == run_id
    ]
    if not notes:
        raise CatalogError(
            [f"{run_id}: not marked wrong and not failed for {package.name}, nothing to learn"]
        )
    steps = source.steps(run_id)
    models = [s for s in steps if s["kind"] == "model" and "input" in s["parts"]]
    if not models:
        raise CatalogError([f"{run_id}: no stored model input, so the question is unknown"])
    messages = source.part(run_id, models[0]["step_id"], "input")
    question = next((m["content"] for m in messages if m.get("role") == "user"), None)
    if not isinstance(question, str) or not question.strip():
        raise CatalogError([f"{run_id}: the stored input has no user message"])
    payload = _decoded(question)
    if not isinstance(payload, dict):
        payload = {"text": question}

    state: dict[str, Any] = {}
    for step in steps:
        if step["kind"] != "tool" or not {"arguments", "result"} <= set(step["parts"]):
            continue
        args = source.part(run_id, step["step_id"], "arguments")[0]
        result = _decoded(source.part(run_id, step["step_id"], "result")[0])
        if not isinstance(result, dict):
            notes.append(f"{step['name']}: a response that is not an object was left out")
        elif not _add_result(state, step["name"], args, result):
            notes.append(f"{step['name']}: answered differently later; the first one is used")
    outputs = [s for s in steps if s["kind"] == "model" and "output" in s["parts"]]
    if outputs:
        answer = source.part(run_id, outputs[-1]["step_id"], "output")[-1].get("content")
        notes.append(f"the wrong answer was: {answer}")

    must_pass = package.spec["evals"].get("must_pass") or ["core"]
    case = {
        "id": f"failure-{run_id.removeprefix('run_')[:12]}",
        "input": payload,
        "suite": must_pass[0],
        "tags": ["failure", f"run:{run_id}"],
        "state": state,
        "expected_answer": "",
        "invented_data": False,
    }
    # The store masks on write; masked again because this goes into a repository.
    return Draft(mask_value(case), [" ".join(str(mask_value(n)).split()) for n in notes])


def patch(catalog: Path, package: Package, draft: Draft) -> str:
    """A `git apply` patch that adds the draft to evals/<agent>/cases.jsonl."""
    name = f"evals/{package.name}/cases.jsonl"
    old = (catalog / name).read_text(encoding="utf-8")
    if f'"{draft.case["id"]}"' in old:
        raise CatalogError([f"{draft.case['id']} is already in {name}"])
    if old and not old.endswith("\n"):
        old += "\n"
    # The notes quote the run and stay out of the repository.
    added = json.dumps(draft.case, ensure_ascii=False) + "\n"
    diff = difflib.unified_diff(
        old.splitlines(keepends=True),
        (old + added).splitlines(keepends=True),
        f"a/{name}",
        f"b/{name}",
    )
    return "".join(diff)
