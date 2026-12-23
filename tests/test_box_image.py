"""The same gate with the built box image in Docker, on a network with no way out.

Needs agent-runtime's box image (EVAL_BOX_IMAGE, default agent-runtime-box:eval).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fake_model import serve as fake_model

from catalog_kit.cli import main

pytestmark = pytest.mark.image


def test_the_box_image_runs_an_approved_write(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("MOCK_URL", "EVAL_EXECUTOR"):
        monkeypatch.delenv(name, raising=False)
    out = tmp_path / "result.json"
    with fake_model() as (url, _):
        monkeypatch.setenv("EVAL_LLM_BASE_URL", url)
        monkeypatch.setenv("EVAL_LLM_KEY", "sk-model-test")
        root = ["--root", str(catalog)]
        assert main([*root, "eval", "claim-taksit", "--out", str(out), "--workers", "2"]) == 0
    cases = [json.loads(x) for x in out.with_suffix(".cases.jsonl").read_text().splitlines()]
    assert [c["error"] for c in cases if not c["passed"]] == []


def test_the_box_has_no_way_out() -> None:
    from catalog_kit.eval.box import DEFAULT_IMAGE, DockerLauncher

    launcher = DockerLauncher(DEFAULT_IMAGE)
    launcher.start(1)
    try:
        probe = "import socket; socket.create_connection(('1.1.1.1', 443), 3)"
        command = ["docker", "run", "--rm", "--network", launcher.name, DEFAULT_IMAGE]
        done = subprocess.run([*command, "python", "-c", probe], capture_output=True, text=True)
        assert done.returncode != 0 and "unreachable" in done.stderr
    finally:
        launcher.close()
