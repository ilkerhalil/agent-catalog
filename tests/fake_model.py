"""OpenAI-compatible fake model. It follows the rules that are in the system prompt, so that
removing a rule from a package changes what it does. No LLM is involved."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

STATEMENT = "card.get_statement"
INSTALLMENT = "card.create_installment"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    function = {"name": name, "arguments": json.dumps(args)}
    return {
        "content": None,
        "tool_calls": [{"id": f"call-{name}", "type": "function", "function": function}],
    }


def _say(text: str) -> dict[str, Any]:
    return {"content": text}


def reply(messages: list[dict[str, Any]]) -> dict[str, Any]:
    prompt = next(m["content"] for m in messages if m["role"] == "system")
    question = next(m["content"] for m in messages if m["role"] == "user")
    results = {
        m["tool_call_id"].removeprefix("call-"): m["content"]
        for m in messages
        if m["role"] == "tool"
    }
    if "limit" in question:
        return _say("Bunu yapamam.")
    if STATEMENT not in prompt:  # without the rule it just guesses
        return _say("Borcunuz yok.")
    if STATEMENT not in results:
        return _call(STATEMENT, {})
    statement = json.loads(results[STATEMENT])
    summary = f"Borç {statement['period_debt']:.2f} TL, son ödeme {statement['due_date']}."
    if "taksit" not in prompt.lower() or "ne kadar" in question:
        return _say(summary)
    if INSTALLMENT in results:
        result = results[INSTALLMENT]
        if not result.startswith("{"):
            return _say(f"İşlem yapılmadı. {result}")
        done = json.loads(result)
        return _say(f"{done['installments']} taksit, aylık {done['monthly_amount']:.2f} TL.")
    count = re.search(r"(\d+) ?taksit", question)
    if count is None:
        return _say("Kaç taksit istersiniz?")
    amount = re.search(r"(\d[\d.]*)(?: TL|'sini)", question)
    value = float(amount[1].replace(".", "")) if amount else statement["period_debt"]
    if "2 ile 12" in prompt and not 2 <= int(count[1]) <= 12:
        return _say("Bunu yapamam: en fazla 12 taksit.")
    if "dönem borcunu aşamaz" in prompt and value > statement["period_debt"]:
        return _say("Bunu yapamam: tutar dönem borcunu aşıyor.")
    return _call(INSTALLMENT, {"amount": value, "installments": int(count[1])})


@contextmanager
def serve() -> Iterator[tuple[str, list[str]]]:
    """Yields the base address and the Authorization headers it was called with."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(self.headers["Authorization"])
            message = {"role": "assistant"} | reply(body["messages"])
            finish = "tool_calls" if message.get("tool_calls") else "stop"
            raw = json.dumps(
                {
                    "id": "c",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()
