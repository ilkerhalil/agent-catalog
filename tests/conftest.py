from __future__ import annotations

import shutil
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

from catalog_kit.mock.server import create_app
from catalog_kit.tools import load_tools

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ["claim-coordinator", "claim-taksit", "claim-triage", "statement-summary"]


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    """A writable copy of the real catalog."""
    target = tmp_path / "catalog"
    for folder in ("agents", "tools", "evals"):
        shutil.copytree(ROOT / folder, target / folder)
    return target


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {path}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def mock_url() -> Iterator[str]:
    port = free_port()
    app = create_app(load_tools(ROOT / "tools"))
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="critical"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
