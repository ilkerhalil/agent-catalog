from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import edit

from catalog_kit.cli import main
from catalog_kit.eval.executor import PlatformExecutor


@pytest.fixture
def evaluate(catalog: Path, mock_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MOCK_URL", mock_url)
    monkeypatch.setenv("EVAL_EXECUTOR", "fake_executor:make")
    monkeypatch.setenv("FAKE_CATALOG", str(catalog))

    def _run(name: str = "result", *extra: str) -> tuple[dict, list[dict]]:
        out = tmp_path / f"{name}.json"
        args = ["--root", str(catalog), "eval", "statement-summary", "--out", str(out), *extra]
        assert main(args) == 0
        cases = out.with_suffix(".cases.jsonl").read_text().splitlines()
        return json.loads(out.read_text()), [json.loads(line) for line in cases]

    return _run


def test_evalkit_runs_the_agent_against_the_mock(evaluate) -> None:
    result, cases = evaluate()
    assert result["success_rate"] == 1.0 and result["suite"] == "statement-summary-v1"
    assert result["suites"]["regression-core"]["passed"]
    assert cases[0]["output"]["tool_calls"] == ["card.get_statement"]


def test_a_broken_prompt_is_caught_and_the_failed_checks_are_named(evaluate, catalog) -> None:
    edit(catalog / "agents/statement-summary/prompt.md", "`card.get_statement`", "araç")
    result, cases = evaluate()
    assert result["success_rate"] == 0.5
    failed = next(c for c in cases if not c["passed"])
    assert failed["case_id"] == "summary"
    assert "tool_called: card.get_statement was not called" in failed["error"]
    assert "fields: missing 12450" in failed["error"]


def test_a_run_of_another_package_is_not_evidence(evaluate, catalog, monkeypatch) -> None:
    import fake_executor

    monkeypatch.setattr(fake_executor, "package_digest", lambda path: "sha256:" + "0" * 64)
    result, cases = evaluate()
    assert result["success_rate"] == 0.0
    assert all("package_digest" in c["error"] for c in cases)


def _platform(runs: list[dict], seen: list[httpx.Request], **kwargs) -> PlatformExecutor:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith(":cancel"):
            return httpx.Response(200, json={})
        run = runs.pop(0) if len(runs) > 1 else runs[0]
        return httpx.Response(202 if request.method == "POST" else 200, json=run)

    return PlatformExecutor(
        "http://platform.invalid", "t", "kartlar", "claim-triage",
        poll=0, transport=httpx.MockTransport(handle), **kwargs,
    )  # fmt: skip


def test_platform_executor_starts_a_run_and_polls_it() -> None:
    done = {"run_id": "run_1", "status": "completed", "result": "ok", "cost_usd": 0.02,
            "package_digest": "sha256:x"}  # fmt: skip
    seen: list[httpx.Request] = []
    executor = _platform([{"run_id": "run_1", "status": "queued"}, done], seen)
    outcome = executor.run("case-1", {"text": "hi"})
    assert (outcome.status, outcome.output, outcome.cost_usd) == ("completed", "ok", 0.02)
    post, get = seen
    assert post.url.path == "/v1/agents/kartlar/claim-triage/runs"
    assert post.headers["Idempotency-Key"] and post.headers["Authorization"] == "Bearer t"
    assert json.loads(post.content) == {"input": {"text": "hi"}, "env": "test", "pilot_group": None}
    assert get.url.path == "/v1/runs/run_1"


def test_platform_executor_cancels_stuck_and_waiting_runs() -> None:
    seen: list[httpx.Request] = []
    stuck = _platform([{"run_id": "run_1", "status": "running"}], seen, timeout=0)
    assert "did not finish" in (stuck.run("c", {}).error or "")
    assert seen[-1].url.path == "/v1/runs/run_1:cancel"
    waiting = _platform([{"run_id": "run_2", "status": "waiting_approval"}], seen)
    assert waiting.run("c", {}).status == "waiting_approval"
    assert seen[-1].url.path == "/v1/runs/run_2:cancel"
