"""What a box sees during a local eval: package, signed manifest, mock tools, platform-api and
the model, behind one address.

It stands in for agentgateway, policy-service, docket and platform-api. It signs with a key made
for this process, so no release or registry key is needed, and the box never sees the model key.
Each run has its own path prefix, which tells the run (and so the case) apart when cases run in
parallel, and keeps one box from reading another's run.
"""

from __future__ import annotations

import base64
import json
import secrets
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from docket.grants import issue_grant
from docket.payload import build_signed_payload
from docket.signers import Ed25519Signer
from platform_contracts import args_digest

from ..digest import package_archive
from ..manifest import docket_manifest
from ..mock.server import CASE_HEADER
from ..package import Package
from ..tools import Tool

ENV = "test"
APPROVAL_MINUTES = 30
KID = "eval"
# 4 MB of data is about 5.4 MB of base64 in the body.
MAX_BODY = 6 * 1024 * 1024


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@dataclass
class Run:
    """The platform-api side of one eval run."""

    case_id: str
    payload: dict[str, Any]
    run_id: str = field(default_factory=lambda: f"run_{uuid.uuid4().hex}")
    token: str = field(default_factory=lambda: secrets.token_hex(16))
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    approvals: list[dict[str, Any]] = field(default_factory=list)
    checkpoints: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    resume: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    suspended_cost: float | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def use_approval(self, tool: str, digest: str) -> bool:
        with self.lock:
            for approval in self.approvals:
                key = (approval["tool"], approval["args_digest"], approval["status"])
                if key == (tool, digest, "approved"):
                    approval["status"] = "used"
                    return True
        return False

    def suspend(
        self, package: Package, tools: dict[str, Tool], body: dict[str, Any]
    ) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        with self.lock:
            known = {a["tool_call_id"]: a for a in self.approvals if a["status"] == "pending"}
        created = []
        for asked in body["approvals"]:
            if asked["tool_call_id"] in known:
                created.append(known[asked["tool_call_id"]])
                continue
            template = tools[asked["tool"]]["summary_template"]
            created.append(
                {
                    "approval_id": f"apr_{uuid.uuid4().hex}",
                    "run_id": self.run_id,
                    "tool": asked["tool"],
                    "args_digest": args_digest(asked["tool"], asked["arguments"]),
                    "summary": template.format(**asked["arguments"]),
                    "status": "pending",
                    "requested_by": "eval",
                    "decided_by": None,
                    "reason": None,
                    "expires_at": (now + timedelta(minutes=APPROVAL_MINUTES)).isoformat(),
                    "used_at": None,
                    "tenant": package.spec["tenant"],
                    "agent": package.name,
                    "tool_call_id": asked["tool_call_id"],
                    "tainted": False,
                    "created_at": now.isoformat(),
                }
            )
        with self.lock:
            self.approvals += [a for a in created if a["tool_call_id"] not in known]
            self.suspended_cost = float(body.get("cost_usd", 0.0))
        return created

    def checkpoint(self, ns: str, checkpoint_id: str | None) -> dict[str, Any] | None:
        with self.lock:
            ids = [
                i
                for (n, i), c in self.checkpoints.items()
                if n == ns and checkpoint_id in (None, i) and "checkpoint_id" in c
            ]
            if not ids:
                return None
            found = self.checkpoints[ns, max(ids)]
            return found | {"writes": list(found["writes"].values())}

    def put_checkpoint(self, ns: str, checkpoint_id: str, body: dict[str, Any]) -> None:
        with self.lock:
            old = self.checkpoints.get((ns, checkpoint_id))
            self.checkpoints[ns, checkpoint_id] = body | {
                "checkpoint_id": checkpoint_id,
                "writes": old["writes"] if old else {},
            }

    def put_writes(self, ns: str, checkpoint_id: str, task_id: str, body: dict[str, Any]) -> None:
        with self.lock:
            # Writes may arrive before their checkpoint.
            found = self.checkpoints.setdefault((ns, checkpoint_id), {"writes": {}})
            for write in body["writes"]:
                entry = {"task_id": task_id, "task_path": body.get("task_path", ""), **write}
                key = (task_id, write["idx"])
                if write["idx"] < 0 or key not in found["writes"]:
                    found["writes"][key] = entry


def _signer(key: Ed25519PrivateKey) -> Ed25519Signer:
    # The SDK only loads a private key from a file.
    with tempfile.NamedTemporaryFile() as pem:
        pem.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        pem.flush()
        return Ed25519Signer(private_key_path=pem.name, kid=KID)


class Gateway:
    def __init__(
        self,
        package: Package,
        tools: dict[str, Tool],
        *,
        mock_url: str,
        llm_base_url: str,
        llm_key: str,
        bind: str = "127.0.0.1",
        otlp_url: str | None = None,
    ) -> None:
        self.package, self.tools = package, tools
        self.otlp_url = otlp_url
        self.manifest = docket_manifest(package)
        self.archive = package_archive(package.path)
        self.mock_url = mock_url.rstrip("/")
        llm = llm_base_url.rstrip("/")
        self.llm_url = (llm if llm.endswith("/v1") else llm + "/v1") + "/chat/completions"
        self.llm_key = llm_key
        self.runs: dict[str, Run] = {}
        self.http = httpx.Client(timeout=300)
        self._key = Ed25519PrivateKey.generate()
        self.signer = _signer(self._key)
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                gateway._handle(self)

            def do_POST(self) -> None:
                gateway._handle(self)

            def do_PUT(self) -> None:
                gateway._handle(self)

            def do_DELETE(self) -> None:
                gateway._handle(self)

        self.server = ThreadingHTTPServer((bind, 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.http.close()

    def jwks(self) -> str:
        raw = self._key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return json.dumps({"keys": [{"kty": "OKP", "crv": "Ed25519", "kid": KID, "x": b64(raw)}]})

    def _envelope(self) -> dict[str, Any]:
        manifest = self.manifest
        expires = datetime.now(UTC) + timedelta(minutes=30)
        identity = {
            "agent": manifest.agent,
            "tenant": manifest.tenant,
            "version": manifest.version,
            "env": ENV,
        }
        signed = build_signed_payload(
            **identity,
            manifest_hash=manifest.sha256(),
            expires_at=expires.isoformat(),
            region="default",
        )
        grant = issue_grant(
            signer=self.signer,
            **identity,
            scopes=list(manifest.data_scopes),
            audience=list(manifest.tools),
            expires_at=expires,
        )
        return identity | {
            "region": "default",
            "manifest": manifest.model_dump(mode="json", exclude_none=True),
            "manifest_hash": manifest.sha256(),
            "signature": self.signer.sign(signed),
            "expires_at": expires.isoformat(),
            "grant": grant,
        }

    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        url = urlsplit(handler.path)
        _, token, *parts = url.path.split("/")
        body = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        run = self.runs.get(token)
        content_type = "application/json"
        try:
            if run is None:
                status, reply = 401, b"{}"
            elif parts == ["mcp"]:
                status, content_type, reply = self._mcp(run, handler, body)
            elif parts == ["v1", "traces"] and self.otlp_url:
                sent = ("Content-Type", "Content-Encoding")
                passed = {name: handler.headers[name] for name in sent if name in handler.headers}
                traces = f"{self.otlp_url.rstrip('/')}/v1/traces"
                status = self.http.post(
                    traces, content=body, headers=passed, timeout=10
                ).status_code
                reply = b"{}"
            else:
                status, value = self._route(run, handler.command, parts, url.query, body)
                reply = value if isinstance(value, bytes) else json.dumps(value).encode()
        except (KeyError, ValueError, TypeError, httpx.HTTPError) as exc:
            status, reply = 500, json.dumps({"error": type(exc).__name__}).encode()
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", content_type)
            handler.send_header("Content-Length", str(len(reply)))
            handler.end_headers()
            handler.wfile.write(reply)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _route(
        self, run: Run, method: str, parts: list[str], query: str, raw: bytes
    ) -> tuple[int, Any]:
        match parts:
            case ["packages", _]:
                return 200, self.archive
            case ["content", "v1", "runs", run_id, "steps", step, part]:
                # Accepted so that spans carry their addresses; an eval keeps no content.
                return 200, {"ref": f"content://{run_id}/{step}/{part}"}
            case ["registry", *_, "resolve"]:
                return 200, self._envelope()
            case ["registry", "v1", "revocations"]:
                return 200, {"cursor": 1, "changes": []}
            case ["registry", *_, "attest"] | ["v1", "traces"]:
                return 200, {}
            case ["platform", "v1", "runs", action] if action.endswith(":suspend"):
                return 200, {"approvals": run.suspend(self.package, self.tools, json.loads(raw))}
            case ["platform", "v1", "runs", _, *rest]:
                return self._platform(run, method, rest, parse_qs(query), raw)
            case ["v1", "chat", "completions"]:
                response = self.http.post(
                    self.llm_url,
                    content=raw,
                    headers={
                        "Authorization": f"Bearer {self.llm_key}",
                        "Content-Type": "application/json",
                    },
                )
                return response.status_code, response.content
        return 404, {}

    def _platform(
        self,
        run: Run,
        method: str,
        rest: list[str],
        query: dict[str, list[str]],
        raw: bytes,
    ) -> tuple[int, Any]:
        ns = query.get("ns", [""])[0]
        match method, rest:
            case "GET", ["input"]:
                return 200, {"input": run.payload, "resume": run.resume}
            case "POST", ["events"]:
                return 200, {}
            case "POST", ["result"]:
                run.result = json.loads(raw)
                return 200, {}
            case "PUT", ["checkpoints", checkpoint_id]:
                if len(raw) > MAX_BODY:
                    return 413, {}
                run.put_checkpoint(ns, checkpoint_id, json.loads(raw))
                return 204, b""
            case "PUT", ["checkpoints", checkpoint_id, "writes", task_id]:
                if len(raw) > MAX_BODY:
                    return 413, {}
                run.put_writes(ns, checkpoint_id, task_id, json.loads(raw))
                return 204, b""
            case "GET", ["checkpoints"]:
                found = run.checkpoint(ns, query.get("checkpoint_id", [None])[0])
                return (200, found) if found else (404, {})
        return 404, {}

    def _refusal(self, code: str, message: str, **details: str) -> tuple[int, str, bytes]:
        error: dict[str, Any] = {"code": code, "message": message, "status": 403}
        if details:
            error["details"] = details
        return 403, "application/json", json.dumps({"error": error}).encode()

    def _mcp(
        self, run: Run, handler: BaseHTTPRequestHandler, body: bytes
    ) -> tuple[int, str, bytes]:
        """Policy like the gateway's (tool in the manifest, approval for a write), then the mock."""
        if handler.command == "POST":
            message = json.loads(body)
            if message.get("method") == "tools/call":
                name = message["params"]["name"]
                if name not in self.manifest.tools:
                    return self._refusal("tool_not_allowed", "the tool is not in the manifest")
                if self.tools[name]["kind"] != "read":
                    digest = args_digest(name, message["params"].get("arguments") or {})
                    if not run.use_approval(name, digest):
                        return self._refusal(
                            "approval_required",
                            "a person must approve this call",
                            tool=name,
                            args_digest=digest,
                        )
        forwarded = {
            key: value
            for key, value in handler.headers.items()
            if key.lower() in ("content-type", "accept") or key.lower().startswith("mcp-")
        }
        response = self.http.request(
            handler.command,
            f"{self.mock_url}/mcp",
            content=body,
            headers=forwarded | {CASE_HEADER: run.case_id},
        )
        return (
            response.status_code,
            response.headers.get("content-type", "application/json"),
            response.content,
        )
