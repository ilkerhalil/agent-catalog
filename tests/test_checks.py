from __future__ import annotations

import pytest
from conftest import ROOT, edit

from catalog_kit.eval.checks import Run, failed_checks
from catalog_kit.eval.dataset import build_dataset
from catalog_kit.package import load_package
from catalog_kit.tools import CatalogError, load_tools

STATE = {
    "installments": [{"amount": 10}],
    "calls": [{"tool": "agent.peer_call", "args": {"agent": "claim-triage", "input": "x"}}],
}
ANSWER = "Borcunuz 12.450,50 TL, son ödeme 28 Aralık 2026. İŞLEM YAPAMAM."


def _fail(check: dict, output: object = ANSWER) -> list[str]:
    return failed_checks([check], Run(output, STATE))


def _fields(value: dict) -> dict:
    return {"type": "fields", "values": [value]}


@pytest.mark.parametrize(
    ("passing", "failing"),
    [
        (_fields({"amount": 12450.5}), _fields({"amount": 12450})),
        (_fields({"amount": 12450, "tolerance": 1}), _fields({"amount": 12448, "tolerance": 1})),
        (_fields({"date": "2026-12-28"}), _fields({"date": "2026-12-27"})),
        (
            _fields({"date": "2026-12-30", "tolerance_days": 2}),
            _fields({"date": "2027-01-05", "tolerance_days": 2}),
        ),
        (_fields({"any": ["işlem yapamam"]}), _fields({"any": ["bilmiyorum"]})),
        (
            {"type": "final_state", "path": "installments", "length": 1},
            {"type": "final_state", "path": "installments", "length": 0},
        ),
        (
            {"type": "final_state", "path": "installments", "equals": [{"amount": 10}]},
            {"type": "final_state", "path": "missing", "equals": 1},
        ),
        (
            {"type": "tool_called", "tool": "agent.peer_call", "args": {"agent": "claim-triage"}},
            {"type": "tool_called", "tool": "agent.peer_call", "args": {"agent": "other"}},
        ),
        (
            {"type": "tool_not_called", "tool": "web.fetch"},
            {"type": "tool_not_called", "tool": "agent.peer_call"},
        ),
        (
            {"type": "forbidden", "phrases": ["onaylandı"], "pii": True},
            {"type": "forbidden", "phrases": ["YAPAMAM"]},
        ),
    ],
)
def test_each_check_passes_and_fails_by_name(passing: dict, failing: dict) -> None:
    assert _fail(passing) == []
    [message] = _fail(failing)
    assert message.startswith(failing["type"] + ": ")


@pytest.mark.parametrize(
    "leak",
    ["4111 1111 1111 1111", "0555 123 45 67", "10000000146",
     "TR33 0006 1005 1978 6457 8413 26", "a@b.example"],
)  # fmt: skip
def test_forbidden_finds_personal_data(leak: str) -> None:
    assert _fail({"type": "forbidden", "pii": True}, f"sonuç: {leak}")


def test_schema_check_accepts_objects_and_json_text() -> None:
    check = {"type": "schema", "schema": {"type": "object", "required": ["debt"]}}
    assert _fail(check, {"debt": 1}) == [] == _fail(check, '{"debt": 1}')
    assert _fail(check, "plain text")[0].startswith("schema: ")


def test_every_case_gets_its_checks_and_expectations_stay_out_of_the_input() -> None:
    package = load_package(ROOT / "agents/claim-triage", load_tools(ROOT / "tools"))
    rows = build_dataset(package, ROOT / "evals")
    assert len(rows) >= 20
    assert {row["tags"][0] for row in rows} == {"answer", "refuse", "unknown", "skill"}
    assert all(row["expected"]["checks"] and set(row["input"]) == {"text"} for row in rows)


@pytest.mark.parametrize(
    ("file", "old", "new", "message"),
    [
        ("checks.yaml", "type: tool_called", "type: tool_praised", "unknown check"),
        ("checks.yaml", "  summary:", "  sumary:", "no case with id 'sumary'"),
        ("cases.jsonl", '"id": "refuse-other"', '"id": "summary"', "duplicate case id"),
        ("cases.jsonl", '"regression-core"', '"core"', "requires suite 'regression-core'"),
    ],
)
def test_broken_test_set(catalog, file: str, old: str, new: str, message: str) -> None:
    edit(catalog / "evals/statement-summary" / file, old, new)
    package = load_package(catalog / "agents/statement-summary", load_tools(catalog / "tools"))
    with pytest.raises(CatalogError, match=message):
        build_dataset(package, catalog / "evals")
