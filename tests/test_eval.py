from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import edit

from catalog_kit.cli import main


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
