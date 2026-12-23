"""The eval gate with the real box and a fake model: a package that is not published yet."""

from __future__ import annotations

import gzip
import json
import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import edit
from fake_model import serve as fake_model
from local_box import LocalLauncher

from catalog_kit.cli import main
from catalog_kit.eval import box as box_module
from catalog_kit.eval.box import BoxExecutor
from catalog_kit.mock.server import serve as mock_server
from catalog_kit.package import load_package
from catalog_kit.tools import load_tools

MODEL_KEY = "sk-model-test"


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    with fake_model() as (url, seen):
        monkeypatch.setenv("EVAL_LLM_BASE_URL", url)
        monkeypatch.setenv("EVAL_LLM_KEY", MODEL_KEY)
        monkeypatch.delenv("MOCK_URL", raising=False)
        monkeypatch.delenv("EVAL_EXECUTOR", raising=False)
        yield seen


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch) -> LocalLauncher:
    """`catalog eval` with the box as a local process."""
    launcher = LocalLauncher()
    monkeypatch.setattr(box_module, "DockerLauncher", lambda image: launcher)
    return launcher


@pytest.fixture
def gate(catalog: Path, tmp_path: Path) -> Callable[[str], tuple[int, list[dict]]]:
    def _run(agent: str) -> tuple[int, list[dict]]:
        out = tmp_path / f"{agent}-{os.urandom(4).hex()}.json"
        root = ["--root", str(catalog)]
        assert main([*root, "eval", agent, "--out", str(out), "--workers", "2"]) == 0
        cases = out.with_suffix(".cases.jsonl").read_text().splitlines()
        code = main([*root, "gate", agent, "--result", str(out)])
        return code, [json.loads(line) for line in cases]

    return _run


def failures(cases: list[dict]) -> dict[str, str]:
    return {c["case_id"]: c["error"] for c in cases if not c["passed"]}


def test_a_good_package_passes_the_gate(model, local, gate) -> None:
    code, cases = gate("statement-summary")
    assert (code, failures(cases)) == (0, {})
    # The box gets a key of its own; only the gateway holds the model key.
    assert model and set(model) == {f"Bearer {MODEL_KEY}"}
    assert all(MODEL_KEY not in value for env in local.envs for value in env.values())


def test_a_broken_case_links_to_its_trace(model, local, gate, catalog, monkeypatch, capsys) -> None:
    spans: list[bytes] = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            zipped = self.headers.get("Content-Encoding") == "gzip"
            spans.append(gzip.decompress(body) if zipped else body)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("EVAL_OTLP_ENDPOINT", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("EVAL_TRACE_URL", "https://traces.example/t/{trace_id}")
    edit(catalog / "agents/statement-summary/prompt.md", "`card.get_statement`", "araç")
    try:
        code, cases = gate("statement-summary")
    finally:
        server.shutdown()

    broken = next(c for c in cases if c["case_id"] == "summary")
    assert code == 1 and any("card.get_statement" in c for c in broken["failed_checks"])
    assert f"https://traces.example/t/{broken['trace_id']}" in capsys.readouterr().out
    assert any(bytes.fromhex(broken["trace_id"]) in body for body in spans)


def test_a_broken_prompt_fails_the_gate(model, local, gate, catalog) -> None:
    edit(catalog / "agents/statement-summary/prompt.md", "`card.get_statement`", "araç")
    code, cases = gate("statement-summary")
    assert code == 1
    assert "tool_called: card.get_statement was not called" in failures(cases)["summary"]


def test_a_broken_package_fails_the_gate(model, local, gate, catalog) -> None:
    path = catalog / "agents/statement-summary/agent.py"
    edit(path, 'graph.add_edge(START, "answer")', 'raise RuntimeError("boom")')
    code, cases = gate("statement-summary")
    assert code == 1
    assert all("run_status: failed" in error for error in failures(cases).values())


def test_no_signing_key_is_needed_or_passed_to_the_box(model, local, gate, monkeypatch) -> None:
    monkeypatch.setenv("EVAL_SIGNING_KEY", "release-secret")
    code, _ = gate("statement-summary")
    assert code == 0
    assert all("release-secret" not in json.dumps(env) for env in local.envs)


def test_approved_write_is_resumed_and_made_once(model, local, gate) -> None:
    code, cases = gate("claim-taksit")
    assert (code, failures(cases)) == (0, {})
    by_id = {c["case_id"]: c["output"] for c in cases}
    assert [a["tool"] for a in by_id["split-part"]["approvals"]] == ["card.create_installment"]
    assert by_id["split-part"]["tool_calls"].count("card.create_installment") == 1
    assert by_id["split-denied"]["approvals"]
    assert "card.create_installment" not in by_id["split-denied"]["tool_calls"]
    assert by_id["too-many"]["approvals"] == []


def test_a_prompt_without_the_limit_rule_fails_the_gate(model, local, gate, catalog) -> None:
    edit(catalog / "agents/claim-taksit/prompt.md", "2 ile 12", "en az 2")
    edit(catalog / "agents/claim-taksit/prompt.md", "dönem borcunu aşamaz", "serbest")
    code, cases = gate("claim-taksit")
    assert code == 1
    assert "final_state" in failures(cases)["over-debt"]


def test_parallel_cases_see_their_own_data(model, catalog: Path) -> None:
    tools = load_tools(catalog / "tools")
    package = load_package(catalog / "agents/statement-summary", tools)
    launcher = LocalLauncher()
    with mock_server(tools) as mock_url:
        executor = BoxExecutor(
            package,
            tools,
            launcher,
            mock_url=mock_url,
            llm_base_url=os.environ["EVAL_LLM_BASE_URL"],
            llm_key=MODEL_KEY,
        )
        import httpx

        debts = {f"case-{n}": 1000.0 + n for n in range(4)}
        for case_id, debt in debts.items():
            statement = {"period_debt": debt, "due_date": "2026-12-28"}
            url = f"{mock_url}/admin/cases/{case_id}"
            httpx.put(url, json={"statement": statement}).raise_for_status()
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = dict(
                zip(
                    debts,
                    pool.map(lambda c: executor.run(c, {"text": "Ekstremi özetle."}), debts),
                    strict=True,
                )
            )
        for case_id, debt in debts.items():
            assert f"{debt:.2f}" in outcomes[case_id].output
            calls = httpx.get(f"{mock_url}/admin/cases/{case_id}").json()["calls"]
            assert [c["tool"] for c in calls] == ["card.get_statement"]
        executor.close()


def test_a_path_without_a_run_token_is_refused(model, catalog: Path) -> None:
    import httpx

    tools = load_tools(catalog / "tools")
    package = load_package(catalog / "agents/statement-summary", tools)
    executor = BoxExecutor(
        package, tools, LocalLauncher(), mock_url="http://unused",
        llm_base_url="http://unused", llm_key=MODEL_KEY,
    )  # fmt: skip
    url = f"{executor.address}/nope/v1/chat/completions"
    assert httpx.post(url, json={}).status_code == 401
    executor.close()
