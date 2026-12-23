"""Launcher that starts the real box (agent-runtime) as a local process instead of a container."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile


class LocalLauncher:
    bind = "127.0.0.1"

    def __init__(self) -> None:
        self.envs: list[dict[str, str]] = []

    def start(self, port: int) -> str:
        return f"http://127.0.0.1:{port}"

    def run(self, env: dict[str, str], timeout: float) -> str:
        self.envs.append(env)
        with tempfile.TemporaryDirectory() as work:
            return subprocess.run(
                [sys.executable, "-m", "agent_box"],
                env=env | {"WORK_DIR": work, "PATH": os.environ["PATH"]},
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=work,
            ).stderr
