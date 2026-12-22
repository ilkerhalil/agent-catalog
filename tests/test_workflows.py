from __future__ import annotations

import yaml
from conftest import ROOT

from catalog_kit.cli import parser


def _workflow(name: str) -> str:
    return (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")


def test_only_the_main_branch_job_sees_the_signing_and_registry_keys() -> None:
    for name in ("ci.yml", "pr.yml"):
        text = _workflow(name)
        assert "EVAL_SIGNING_KEY" not in text and "REGISTRY_API_KEY" not in text
        assert "pull_request_target" not in text
    release = yaml.safe_load(_workflow("release.yml"))
    assert release[True] == {"push": release[True]["push"]}  # YAML reads `on` as True
    assert release[True]["push"]["branches"] == ["main"]
    assert release["jobs"]["release"]["environment"] == "release"


def test_workflows_only_call_commands_that_exist() -> None:
    commands = parser()._subparsers._group_actions[0].choices  # type: ignore[union-attr]
    for name in ("pr.yml", "release.yml"):
        used = {w.split()[0] for w in _workflow(name).split("uv run catalog ")[1:]}
        assert used and used <= set(commands)
