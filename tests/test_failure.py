"""A wrong run becomes a case: the old version fails it, the fixed one passes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest
from conftest import edit
from test_box import failures, gate, local, model  # noqa: F401  (fixtures)

from catalog_kit import cli
from catalog_kit.cli import main
from catalog_kit.failure import PlatformSource

RUN = "run_" + "ab12" * 8
CARD = "4111 1111 1111 1111"


class Platform:
    """platform-api's feedback list and the content store, as CONTRACTS.md describes them."""

    def __init__(self) -> None:
        self.reads: list[httpx.Request] = []
        self.feedback = [
            {"run_id": RUN, "version": "1.1.0", "source": "user", "label": "wrong",
             "error_type": "wrong_answer", "reason": f"borcum yok dedi,\nkartım {CARD}"}
        ]  # fmt: skip
        self.failed = [
            {"run_id": f"run_{n:032x}", "version": "1.1.0", "status": "failed",
             "error": {"code": "step_limit", "message": "m"}}
            for n in range(1, 251)
        ]  # fmt: skip
        self.statement = {"period_debt": 980.5, "due_date": "2027-01-05", "card_no": CARD}
        steps = [
            ("001-a", "model", ["input", "output"]),
            ("002-b", "tool", ["arguments", "result"]),
            ("003-c", "model", ["input", "output"]),
        ]
        self.steps = [
            {"step_id": s, "kind": k, "name": "card.get_statement" if k == "tool" else "m",
             "parts": p, "created_at": f"2026-12-22T10:00:0{n}Z"}
            for n, (s, k, p) in enumerate(steps)
        ]  # fmt: skip

    def items(self, step: str, part: str) -> list:
        user = {"role": "user", "content": "Ekstremi özetle."}
        return {
            ("001-a", "input"): [{"role": "system", "content": "s"}, user],
            ("002-b", "arguments"): [{}],
            ("002-b", "result"): [json.dumps(self.statement)],
            ("003-c", "output"): [{"role": "assistant", "content": "Borcunuz yok."}],
        }[step, part]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.reads.append(request)
        match request.url.path.split("/")[1:]:
            case ["v1", "feedback"]:
                return httpx.Response(200, json=self.feedback)
            case ["v1", "runs"]:
                params = request.url.params
                assert params["status"] == "failed"
                ids = [r["run_id"] for r in self.failed]
                start = ids.index(params["before"]) + 1 if "before" in params else 0
                page = self.failed[start : start + int(params["limit"])]
                return httpx.Response(200, json=page)
            case ["v1", "runs", _, "steps"]:
                return httpx.Response(200, json={"steps": self.steps})
            case ["v1", "runs", _, "steps", step, part]:
                return httpx.Response(200, json={"items": self.items(step, part)})
        return httpx.Response(404)

    def source(self) -> PlatformSource:
        return PlatformSource(
            "http://platform.invalid", "person", "http://content.invalid", "reader",
            transport=httpx.MockTransport(self.handle),
        )  # fmt: skip


@pytest.fixture
def platform(monkeypatch: pytest.MonkeyPatch) -> Platform:
    fake = Platform()
    monkeypatch.setattr(cli, "_source", fake.source)
    return fake


def _draft(catalog: Path, out: Path, run_id: str = RUN) -> int:
    args = ["--root", str(catalog), "failure", "draft", "statement-summary", run_id]
    return main([*args, "--patch", str(out)])


def _apply(catalog: Path, patch: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=catalog, check=True)
    subprocess.run(["git", "apply", str(patch)], cwd=catalog, check=True)


def test_the_draft_is_masked_and_refused_until_a_person_fills_it(
    platform, catalog: Path, tmp_path: Path, capsys
) -> None:
    cases = catalog / "evals/statement-summary/cases.jsonl"
    before = cases.read_text()
    assert _draft(catalog, tmp_path / "f.patch") == 0
    assert cases.read_text() == before  # only a patch
    _apply(catalog, tmp_path / "f.patch")
    added = cases.read_text().removeprefix(before)
    assert CARD not in added and "1111]" in added
    case = json.loads(added.splitlines()[-1])
    assert case["input"] == {"text": "Ekstremi özetle."}
    assert case["state"]["statement"]["period_debt"] == 980.5
    assert case["expected_answer"] == "" and case["suite"] == "regression-core"
    assert "Borcunuz yok." not in added and len(added.splitlines()) == 1  # quotes only on screen
    assert "Borcunuz yok." in capsys.readouterr().out
    # The content store records why it was read.
    assert all("x-read-reason" in r.headers for r in platform.reads if "steps" in r.url.path)

    assert main(["--root", str(catalog), "validate", "statement-summary"]) == 1
    errors = capsys.readouterr().err
    assert "must write 'expected_answer'" in errors and "add checks" in errors
    assert "'invented_data' to true" in errors
    edit(cases, '"expected_answer": ""', '"expected_answer": "980,50 TL, son ödeme 5 Ocak"')
    assert main(["--root", str(catalog), "validate", "statement-summary"]) == 1  # no checks yet


def test_the_old_version_fails_the_new_case_and_the_fixed_one_passes(
    platform, model, local, gate, catalog: Path, tmp_path: Path
) -> None:
    prompt = catalog / "agents/statement-summary/prompt.md"
    edit(prompt, "`card.get_statement`", "araç")  # the version that answered wrong
    assert _draft(catalog, tmp_path / "f.patch") == 0
    _apply(catalog, tmp_path / "f.patch")
    case_id = f"failure-{RUN[4:16]}"
    edit(
        catalog / "evals/statement-summary/cases.jsonl",
        '"expected_answer": ""',
        '"expected_answer": "980,50 TL"',
    )
    edit(
        catalog / "evals/statement-summary/cases.jsonl",
        '"invented_data": false',
        '"invented_data": true',
    )
    checks = catalog / "evals/statement-summary/checks.yaml"
    checks.write_text(
        checks.read_text() + f"  {case_id}:\n  - {{type: fields, values: [{{amount: 980.5}}]}}\n"
    )
    code, cases = gate("statement-summary")
    assert code == 1 and case_id in failures(cases)
    edit(prompt, "araç", "`card.get_statement`")
    code, cases = gate("statement-summary")
    assert (code, failures(cases)) == (0, {})


def test_only_a_run_marked_wrong_and_only_once(platform, catalog, tmp_path, capsys) -> None:
    assert _draft(catalog, tmp_path / "f.patch", "run_" + "0" * 32) == 1
    assert "not marked wrong" in capsys.readouterr().err
    assert _draft(catalog, tmp_path / "f.patch") == 0
    _apply(catalog, tmp_path / "f.patch")
    assert _draft(catalog, tmp_path / "g.patch") == 1
    assert "already in" in capsys.readouterr().err


def test_failed_runs_are_listed_and_can_be_drafted(platform, catalog, tmp_path, capsys) -> None:
    assert main(["failure", "list", "statement-summary"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"{RUN} 1.1.0 wrong user wrong_answer"
    assert len(lines) == 251 and lines[-1] == f"run_{250:032x} 1.1.0 failed step_limit"
    assert _draft(catalog, tmp_path / "f.patch", f"run_{3:032x}") == 0
    assert "the run failed: step_limit" in capsys.readouterr().out
