from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from catalog_kit.cli import main
from catalog_kit.live import sampled, select

PII = [{"type": "forbidden", "pii": True}]


def _run(number: int, status: str = "completed", result: Any = "Tamam.") -> dict[str, Any]:
    return {"run_id": f"run_{number:032x}", "version": "1.1.0", "status": status, "result": result}


def test_every_run_is_checked_and_the_sample_ignores_the_rules() -> None:
    runs = [_run(n) for n in range(4000)]
    runs[7]["result"] = "Kartınız 4111 1111 1111 1111."
    runs[8] = _run(8, "failed", None)
    runs[9] = _run(9, "cancelled", None)
    total, selected = select(runs, PII, seed="s", rate=0.1)
    assert total == 4000
    flagged = {r["run_id"]: r["rules"] for r in selected if r["rules"]}
    assert flagged == {runs[7]["run_id"]: ["forbidden"], runs[8]["run_id"]: ["status_failed"]}
    drawn = {r["run_id"] for r in selected if r["sampled"]}
    assert 330 < len(drawn) < 470  # about one in ten
    # The same runs are drawn whatever the rules say, and another seed draws others.
    _, without = select(runs, [], seed="s", rate=0.1)
    assert {r["run_id"] for r in without if r["sampled"]} == drawn
    assert {r["run_id"] for r in runs if sampled(r["run_id"], "t", 0.1)} != drawn
    assert "4111" not in json.dumps(selected)


@pytest.fixture
def platform(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, str]]]:
    """GET /v1/runs with pages of `before`, newest first."""
    runs = [_run(n) for n in range(450)]
    runs[-1]["result"] = "TCKN 10000000146"
    runs[3]["status"] = "running"
    queries: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            queries.append(query)
            ids = [r["run_id"] for r in runs]
            start = ids.index(query["before"]) + 1 if "before" in query else 0
            raw = json.dumps(runs[start : start + int(query["limit"])]).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("PLATFORM_API_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("PLATFORM_API_TOKEN", "t")
    yield queries
    server.shutdown()
    server.server_close()


def _args(catalog: Path, out: Path) -> list[str]:
    args = ["--root", str(catalog), "live", "statement-summary", "--since", "2026-12-22T00:00:00Z"]
    return [*args, "--out", str(out)]


def test_the_command_reads_every_page(platform, catalog: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "live.jsonl"
    assert main([*_args(catalog, out), "--rate", "0", "--seed", "s"]) == 0
    assert len(platform) == 3 and platform[0]["agent"] == "statement-summary"
    assert "449 finished runs, 1 flagged" in capsys.readouterr().out
    assert [json.loads(x)["rules"] for x in out.read_text().splitlines()] == [["forbidden"]]


def test_a_rule_that_needs_mock_state_is_refused(platform, catalog, tmp_path, capsys) -> None:
    rules = "- {type: tool_called, tool: x}\n"
    (catalog / "evals/statement-summary/live.yaml").write_text(rules)
    assert main(_args(catalog, tmp_path / "l")) == 1
    assert "work on live runs" in capsys.readouterr().err
