"""Run a case in the real box image of agent-runtime, so that a package that is not published
yet can be evaluated: what a PR changes is what runs.

Docker starts the box on a network with no way out. The only thing on it is a relay to the local
gateway (gateway.py). A write tool stops the run for an approval; the case says whether it is
given, and a new box continues the run, as on the platform.
"""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Protocol

from ..package import Package, load_package
from ..tools import Tool, load_tools
from .executor import Outcome
from .gateway import ENV, Gateway, Run, b64

DEFAULT_IMAGE = "agent-runtime-box:eval"
RELAY_PORT = 9000
MAX_ATTEMPTS = 5
DENIAL_REASON = "Onaylanmadı."
# Copies bytes between the box and the gateway on the Docker host.
RELAY = """
import socket, sys, threading
def pipe(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass
def serve(client):
    with client, socket.create_connection(("host.docker.internal", int(sys.argv[1]))) as up:
        back = threading.Thread(target=pipe, args=(up, client))
        back.start()
        pipe(client, up)
        back.join()
server = socket.create_server(("0.0.0.0", int(sys.argv[2])))
print("ready", flush=True)
while True:
    threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
"""


class Launcher(Protocol):
    bind: str

    def start(self, port: int) -> str:
        """Make the gateway on `port` reachable for boxes; return the address they use."""

    def run(self, env: dict[str, str], timeout: float) -> str:
        """Run one box to its end; return what it wrote to stderr."""


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def _checked(*args: str) -> None:
    done = _docker(*args)
    if done.returncode:
        raise OSError(f"docker {args[0]} failed: {done.stderr.strip()}")


class DockerLauncher:
    # The relay reaches the gateway through the Docker host; every path needs a run token.
    bind = "0.0.0.0"

    def __init__(self, image: str) -> None:
        self.image = image
        self.name = f"agent-catalog-eval-{uuid.uuid4().hex[:8]}"

    def start(self, port: int) -> str:
        atexit.register(self.close)
        _checked("network", "create", "--internal", self.name)
        _checked(
            "run", "-d", "--name", f"{self.name}-relay", "--memory", "128m",
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--add-host", "host.docker.internal:host-gateway",
            self.image, "python", "-c", RELAY, str(port), str(RELAY_PORT),
        )  # fmt: skip
        _checked("network", "connect", "--alias", "gateway", self.name, f"{self.name}-relay")
        deadline = time.monotonic() + 30
        while "ready" not in _docker("logs", f"{self.name}-relay").stdout:
            if time.monotonic() > deadline:
                raise OSError("the eval relay did not start")
            time.sleep(0.1)
        return f"http://gateway:{RELAY_PORT}"

    def run(self, env: dict[str, str], timeout: float) -> str:
        name = f"{self.name}-{uuid.uuid4().hex[:8]}"
        options = [item for key, value in env.items() for item in ("-e", f"{key}={value}")]
        try:
            return _docker(
                "run", "--rm", "--name", name, "--network", self.name, "--read-only",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "512m",
                "--pids-limit", "256", "--tmpfs", "/work:uid=10001", "-e", "HOME=/work",
                "-e", "TMPDIR=/work", *options, self.image,
                timeout=timeout,
            ).stderr  # fmt: skip
        except subprocess.TimeoutExpired:
            _docker("rm", "-f", name)
            return f"the box did not finish in {timeout:.0f}s"

    def close(self) -> None:
        _docker("rm", "-f", f"{self.name}-relay")
        _docker("network", "rm", self.name)


class BoxExecutor:
    def __init__(
        self,
        package: Package,
        tools: dict[str, Tool],
        launcher: Launcher,
        *,
        mock_url: str,
        llm_base_url: str,
        llm_key: str,
        model_prices: str | None = None,
        otlp_url: str | None = None,
    ) -> None:
        self.package, self.launcher = package, launcher
        self.prices = model_prices or json.dumps({package.spec["model"]: [0, 0]})
        self.gateway = Gateway(
            package,
            tools,
            mock_url=mock_url,
            llm_base_url=llm_base_url,
            llm_key=llm_key,
            bind=launcher.bind,
            otlp_url=otlp_url,
        )
        self.address = launcher.start(self.gateway.port)

    @classmethod
    def from_env(cls) -> BoxExecutor:
        path = Path(os.environ["EVAL_PACKAGE_PATH"])
        tools = load_tools(path.parents[1] / "tools")
        return cls(
            load_package(path, tools),
            tools,
            DockerLauncher(os.environ.get("EVAL_BOX_IMAGE", DEFAULT_IMAGE)),
            mock_url=os.environ["MOCK_URL"],
            llm_base_url=os.environ["EVAL_LLM_BASE_URL"],
            llm_key=os.environ["EVAL_LLM_KEY"],
            model_prices=os.environ.get("EVAL_MODEL_PRICES"),
            otlp_url=os.environ.get("EVAL_OTLP_ENDPOINT"),
        )

    def _box_env(self, run: Run, budget: float) -> dict[str, str]:
        spec = self.package.spec
        base = f"{self.address}/{run.token}"
        claims = {"sub": "eval", "subject_type": "employee", "chain": [self.package.name]}
        return {
            "RUN_ID": run.run_id,
            "RUN_TOKEN": f"{b64(b'{}')}.{b64(json.dumps(claims).encode())}.{run.token}",
            "LLM_KEY": run.token,
            "TRACEPARENT": f"00-{run.trace_id}-{uuid.uuid4().hex[:16]}-01",
            "PACKAGE_REF": f"packages/{self.package.digest.removeprefix('sha256:')}.tar.gz",
            "PACKAGE_DIGEST": self.package.digest,
            "TENANT": spec["tenant"],
            "AGENT": self.package.name,
            "AGENT_VERSION": spec["version"],
            "RUN_ENV": ENV,
            "MAX_SECONDS": str(spec["limits"]["max_seconds"]),
            "MAX_STEPS": str(spec["limits"]["max_steps"]),
            "BUDGET_USD": str(budget),
            "GATEWAY_URL": base,
            "LLM_BASE_URL": base,
            "REGISTRY_PUBLIC_KEY": self.gateway.jwks(),
            "OTEL_EXPORTER_OTLP_ENDPOINT": base,
            "MODEL_PRICES": self.prices,
        }

    def run(self, case_id: str, payload: dict[str, Any], decision: str = "approve") -> Outcome:
        spec = self.package.spec
        run = Run(case_id, payload)
        self.gateway.runs[run.token] = run
        budget, cost = float(spec["budget_usd_per_run"]), 0.0
        try:
            for _ in range(MAX_ATTEMPTS):
                run.suspended_cost = None
                log = self.launcher.run(
                    self._box_env(run, budget - cost), spec["limits"]["max_seconds"] + 30
                )
                if run.result is not None:
                    error = run.result.get("error")
                    return self._outcome(
                        run,
                        run.result["status"],
                        cost + run.result.get("cost_usd", 0.0),
                        output=run.result.get("result"),
                        error=str(error) if error else None,
                    )
                if run.suspended_cost is None:
                    return self._outcome(
                        run, "failed", cost, error=f"the box reported nothing: {log[-500:]}"
                    )
                cost += run.suspended_cost
                run.resume = {"decisions": self._decide(run, decision)}
            return self._outcome(run, "failed", cost, error="the run asked for approval too often")
        finally:
            del self.gateway.runs[run.token]

    def _decide(self, run: Run, decision: str) -> list[dict[str, Any]]:
        status = "approved" if decision == "approve" else "denied"
        reason = None if status == "approved" else DENIAL_REASON
        decided = []
        for approval in run.approvals:
            if approval["status"] == "pending":
                approval |= {"status": status, "reason": reason, "decided_by": "eval-approver"}
                decided.append(
                    {k: approval[k] for k in ("approval_id", "tool_call_id", "tool")}
                    | {"args_digest": approval["args_digest"], "status": status, "reason": reason}
                )
        return decided

    def _outcome(
        self,
        run: Run,
        status: str,
        cost: float,
        *,
        output: Any = None,
        error: str | None = None,
    ) -> Outcome:
        approvals = [{"tool": a["tool"], "summary": a["summary"]} for a in run.approvals]
        trace_id = run.trace_id if self.gateway.otlp_url else None  # else nobody kept the trace
        return Outcome(status, output, error, cost, self.package.digest, trace_id, approvals)

    def close(self) -> None:
        self.gateway.close()
