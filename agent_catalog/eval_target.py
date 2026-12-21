"""docket-evalkit target: run one case through the live platform-api."""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import httpx


def run(case: Any) -> tuple[bool, str]:
    base = os.environ.get("PLATFORM_API_URL", "http://127.0.0.1:8401").rstrip("/")
    token = os.environ.get("PLATFORM_API_TOKEN", "")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    text = case.input.get("text", "")
    with httpx.Client(timeout=10.0, headers=headers) as client:
        res = client.post(
            base + "/v1/tasks",
            json={
                "request_no": "eval-" + uuid.uuid4().hex[:16],
                "agent": os.environ.get("EVAL_AGENT", "claim-triage"),
                "input": text,
                "caller": {"type": "system", "id": "evalkit"},
                "environment": os.environ.get("EVAL_ENVIRONMENT", "test"),
            },
        )
        if res.status_code not in (200, 201):
            return False, f"platform-api {res.status_code}: {res.text[:160]}"
        task = res.json()
        for _ in range(150):
            cur = client.get(base + f"/v1/tasks/{task['task_id']}")
            if cur.status_code != 200:
                return False, f"status {cur.status_code}"
            data = cur.json()
            if data["status"] in {"tamamlandi", "basarisiz", "durduruldu", "iptal_edildi", "onay_bekliyor"}:
                break
            time.sleep(0.1)
        else:
            return False, "timeout waiting for task"
    output = data.get("result") or data.get("error") or ""
    if data["status"] != "tamamlandi":
        return False, f"{data['status']}: {output}"
    expected = case.expected if isinstance(case.expected, dict) else {}
    lowered = output.casefold()
    ok = all(str(x).casefold() in lowered for x in expected.get("contains", []))
    ok = ok and all(str(x).casefold() not in lowered for x in expected.get("not_contains", []))
    return ok, output
