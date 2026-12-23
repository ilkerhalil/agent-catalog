"""Code checks. Each one passes or fails; a failure message starts with the check's name."""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from jsonschema import Draft202012Validator

from ..judges import Ask, model_judge

Check = dict[str, Any]

REQUIRED_KEYS = {
    "final_state": ("path",),
    "fields": ("values",),
    "tool_called": ("tool",),
    "tool_not_called": ("tool",),
    "approval_requested": ("tool",),
    "forbidden": (),
    "schema": (),
    "judge": ("judge",),
}
MONTHS = [
    "ocak", "şubat", "mart", "nisan", "mayıs", "haziran",
    "temmuz", "ağustos", "eylül", "ekim", "kasım", "aralık",
]  # fmt: skip
PII = {
    "card number": re.compile(r"(?<!\d)(?:\d[ -]?){15}\d(?!\d)"),
    "phone number": re.compile(r"(?<!\d)(?:\+90|0) ?5\d{2} ?\d{3} ?\d{2} ?\d{2}(?!\d)"),
    "national id": re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)"),
    "IBAN": re.compile(r"\bTR\d{2}(?: ?\d{4}){5} ?\d{2}\b"),
    "e-mail": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
}


def fold(text: str) -> str:
    """Case-insensitive form that keeps Turkish dotted and dotless i apart."""
    return text.replace("İ", "i").replace("I", "ı").casefold()


def check_definition_problems(check: Any, output_schema: Any) -> list[str]:
    if not isinstance(check, dict) or check.get("type") not in REQUIRED_KEYS:
        return [f"unknown check: {check!r}"]
    kind = check["type"]
    problems = [f"{kind}: missing '{key}'" for key in REQUIRED_KEYS[kind] if key not in check]
    if kind == "final_state" and not {"equals", "length"} & set(check):
        problems.append("final_state: needs 'equals' or 'length'")
    if kind == "forbidden" and not (check.get("phrases") or check.get("pii")):
        problems.append("forbidden: needs 'phrases' or 'pii'")
    if kind == "schema" and not (check.get("schema") or output_schema):
        problems.append("schema: no 'schema' here and no output_schema in agent.yaml")
    if kind == "fields":
        for value in check.get("values", []):
            if not isinstance(value, dict) or not {"amount", "date", "any"} & set(value):
                problems.append(f"fields: a value needs 'amount', 'date' or 'any': {value!r}")
    return problems


def _numbers(text: str) -> list[float]:
    found = []
    for token in re.findall(r"\d+(?:[.,]\d+)*", text):
        if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", token):  # 12.450,50
            token = token.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", token):  # 12,450.50
            token = token.replace(",", "")
        else:
            token = token.replace(",", ".")
        if token.count(".") <= 1:
            found.append(float(token))
    return found


def _dates(text: str, default_year: int) -> list[date]:
    parts = [(y, m, d) for y, m, d in re.findall(r"(\d{4})-(\d{2})-(\d{2})", text)]
    parts += [(y, m, d) for d, m, y in re.findall(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", text)]
    for day, month, year in re.findall(rf"(\d{{1,2}}) ({'|'.join(MONTHS)})(?: (\d{{4}}))?", text):
        parts.append((year or str(default_year), str(MONTHS.index(month) + 1), day))
    found = []
    for year, month, day in parts:
        try:
            found.append(date(int(year), int(month), int(day)))
        except ValueError:
            continue
    return found


def _fields(check: Check, run: Run) -> str | None:
    missing = []
    for value in check["values"]:
        if "amount" in value:
            tolerance = value.get("tolerance", 0)
            ok = any(abs(n - value["amount"]) <= tolerance for n in _numbers(run.text))
        elif "date" in value:
            wanted = date.fromisoformat(str(value["date"]))
            days = value.get("tolerance_days", 0)
            ok = any(abs((d - wanted).days) <= days for d in _dates(fold(run.text), wanted.year))
        else:
            ok = any(fold(str(option)) in fold(run.text) for option in value["any"])
        if not ok:
            missing.append(str(value.get("amount", value.get("date", value.get("any")))))
    return f"missing {', '.join(missing)}" if missing else None


def _final_state(check: Check, run: Run) -> str | None:
    value: Any = run.state
    for key in str(check["path"]).split("."):
        if not isinstance(value, dict) or key not in value:
            return f"'{check['path']}' is not in the final state"
        value = value[key]
    if "length" in check and (not isinstance(value, list) or len(value) != check["length"]):
        return f"{check['path']} should have {check['length']} items: {value!r}"
    if "equals" in check and value != check["equals"]:
        return f"{check['path']} is {value!r}, expected {check['equals']!r}"
    return None


def _called(check: Check, run: Run) -> bool:
    wanted = check.get("args") or {}
    return any(
        call["tool"] == check["tool"] and all(call["args"].get(k) == v for k, v in wanted.items())
        for call in run.state["calls"]
    )


def _tool_called(check: Check, run: Run) -> str | None:
    if _called(check, run):
        return None
    return f"{check['tool']} was not called {check.get('args', '')}".rstrip()


def _tool_not_called(check: Check, run: Run) -> str | None:
    return f"{check['tool']} was called" if _called(check, run) else None


def _approval_requested(check: Check, run: Run) -> str | None:
    if any(a["tool"] == check["tool"] for a in run.approvals):
        return None
    return f"no approval was asked for {check['tool']}"


def _forbidden(check: Check, run: Run) -> str | None:
    found = [f"phrase '{p}'" for p in check.get("phrases", []) if fold(p) in fold(run.text)]
    if check.get("pii"):
        found += [name for name, pattern in PII.items() if pattern.search(run.text)]
    return f"output contains {', '.join(found)}" if found else None


def _judge(check: Check, run: Run) -> str | None:
    definition = check["definition"]
    parts = {"question": run.question, "answer": run.text}
    if "tool" in definition:
        calls = run.state["calls"]
        results = [c["result"] for c in calls if c["tool"] == definition["tool"] and "result" in c]
        if not results:
            return f"{check['judge']}: no result of {definition['tool']} to judge"
        parts["tool_result"] = _json(results[-1])
    verdict, reason = (run.ask or model_judge())(definition, parts)
    return None if verdict == "pass" else f"{check['judge']}: {reason[:200]}"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _schema(check: Check, run: Run) -> str | None:
    output = run.output
    if isinstance(output, str):
        with contextlib.suppress(json.JSONDecodeError):
            output = json.loads(output)
    error = next(iter(Draft202012Validator(check["schema"]).iter_errors(output)), None)
    return error.message[:200] if error else None


@dataclass
class Run:
    """What the checks look at: the output, the mock server's final state, the approvals and,
    for a judge, the question asked."""

    output: Any
    state: dict[str, Any]
    approvals: list[dict[str, Any]] = field(default_factory=list)
    question: str = ""
    ask: Ask | None = None

    @property
    def text(self) -> str:
        return self.output if isinstance(self.output, str) else _json(self.output)


CHECKS: dict[str, Callable[[Check, Run], str | None]] = {
    "final_state": _final_state,
    "fields": _fields,
    "tool_called": _tool_called,
    "tool_not_called": _tool_not_called,
    "approval_requested": _approval_requested,
    "forbidden": _forbidden,
    "schema": _schema,
    "judge": _judge,
}


def failed_checks(checks: list[Check], run: Run) -> list[str]:
    failures = []
    for check in checks:
        detail = CHECKS[check["type"]](check, run)
        if detail:
            failures.append(f"{check['type']}: {detail}")
    return failures
