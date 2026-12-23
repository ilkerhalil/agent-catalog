"""platform-api imports the failure drafter and the checks without the pipeline's dependencies."""

from __future__ import annotations

import subprocess
from pathlib import Path

from conftest import ROOT


def test_failure_drafting_needs_only_the_core_dependencies(tmp_path: Path) -> None:
    venv = tmp_path / "venv"
    python = venv / "bin/python"

    def run(*command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(command, cwd=ROOT, capture_output=True, text=True)

    assert run("uv", "venv", "-q", "--python", "3.12", str(venv)).returncode == 0
    installed = run("uv", "pip", "install", "-q", "--python", str(python),
                    "../platform-ops/contracts", ".")  # fmt: skip
    assert installed.returncode == 0, installed.stderr
    imported = run(str(python), "-I", "-c",
                   "from catalog_kit.eval.checks import check_definition_problems\n"
                   "from catalog_kit.failure import PlatformSource, draft_case, patch\n"
                   "from catalog_kit.package import load_package\n"
                   "from catalog_kit.tools import load_tools\n"
                   "load_package('agents/claim-triage', load_tools('tools'))")  # fmt: skip
    assert imported.returncode == 0, imported.stderr
    listed = run("uv", "pip", "list", "--python", str(python)).stdout
    assert not [name for name in ("docket", "mcp ", "starlette", "uvicorn") if name in listed]
