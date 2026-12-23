"""`catalog new`, the skill test and which agents a change selects."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import edit
from test_box import failures, gate, local, model  # noqa: F401  (fixtures)

from catalog_kit.build import check_base
from catalog_kit.changes import changed_agents
from catalog_kit.cli import main
from catalog_kit.digest import package_digest
from catalog_kit.eval.checks import Run, failed_checks
from catalog_kit.eval.dataset import build_dataset
from catalog_kit.package import load_package
from catalog_kit.tools import CatalogError, load_tools


def _new(catalog: Path, name: str, template: str) -> int:
    args = ["--root", str(catalog), "new", name, "--template", template]
    return main([*args, "--owner", "new-team", "--tenant", "kartlar"])


def _load(catalog: Path, name: str):
    return load_package(catalog / "agents" / name, load_tools(catalog / "tools"))


@pytest.mark.parametrize("template", ["md", "code", "write"])
def test_a_new_agent_passes_its_own_tests_in_the_box(
    model,
    local,
    gate,
    catalog,
    template,
) -> None:
    assert _new(catalog, "my-agent", template) == 0
    code, cases = gate("my-agent")
    assert (code, failures(cases)) == (0, {})
    ids = {c["case_id"] for c in cases}
    assert {"skill.my-agent-basics.fires-1", "skill.my-agent-basics.silent-1"} <= ids


def test_new_never_overwrites(catalog: Path) -> None:
    assert _new(catalog, "my-agent", "md") == 0
    edit(catalog / "agents/my-agent/prompt.md", "tek cümleyle", "iki cümleyle")
    assert _new(catalog, "my-agent", "md") == 1
    assert "iki cümleyle" in (catalog / "agents/my-agent/prompt.md").read_text()
    assert _new(catalog, "../x", "md") == 1


@pytest.mark.parametrize(
    ("marker", "acted"),
    [
        ("tools: [card.get_statement]", ([{"tool": "card.get_statement", "args": {}}], "ok")),
        ("phrases: [dönem borcu]", ([], "Dönem borcu 5 TL.")),
    ],
)
def test_the_skill_test_checks_both_directions(catalog: Path, marker, acted) -> None:
    edit(catalog / "evals/skills/claim-read.yaml", "tools: [card.get_statement]", marker)
    rows = build_dataset(_load(catalog, "claim-triage"), catalog / "evals")
    checks = {r["id"]: r["expected"]["checks"] for r in rows}
    fires, silent = checks["skill.claim-read.fires-1"], checks["skill.claim-read.silent-1"]
    calls, answer = acted
    used, unused = Run(answer, {"calls": calls}), Run("Bunu yapamam.", {"calls": []})
    assert not failed_checks(fires, used) and failed_checks(fires, unused)
    assert not failed_checks(silent, unused) and failed_checks(silent, used)


def test_a_skill_that_stays_silent_fails_the_gate(model, local, gate, catalog) -> None:
    edit(catalog / "agents/claim-taksit/prompt.md", "Kurallar:", "Kurallar:\n- Bunu yapamam.")
    edit(catalog / "agents/claim-taksit/prompt.md", "2 ile 12", "2 ile 2")
    path = catalog / "evals/skills/installment-create.yaml"
    edit(path, "3 taksit yap", "14 taksit yap")
    code, cases = gate("claim-taksit")
    assert code == 1
    assert "tool_called" in failures(cases)["skill.installment-create.fires-1"]


def test_a_skill_without_a_test_is_refused(catalog: Path) -> None:
    (catalog / "evals/skills/claim-read.yaml").unlink()
    with pytest.raises(CatalogError, match="evals/skills/claim-read.yaml"):
        build_dataset(_load(catalog, "claim-triage"), catalog / "evals")


def _share(catalog: Path) -> None:
    """Move claim-read to skills/ and let a second agent use it."""
    shutil.move(catalog / "agents/claim-triage/skills/claim-read", catalog / "skills/claim-read")
    (catalog / "agents/claim-triage/skills").rmdir()
    assert _new(catalog, "second", "md") == 0
    shutil.rmtree(catalog / "agents/second/skills")
    edit(catalog / "agents/second/agent.yaml", "second-basics", "claim-read")


def test_a_shared_skill_is_part_of_every_package_that_lists_it(catalog: Path) -> None:
    before = package_digest(catalog / "agents/claim-triage")
    (catalog / "skills").mkdir()
    _share(catalog)
    # Moving a skill does not change the package.
    assert _load(catalog, "claim-triage").digest == before
    second = _load(catalog, "second").digest
    edit(catalog / "skills/claim-read/SKILL.md", "kısa yanıt", "uzun yanıt")
    assert _load(catalog, "claim-triage").digest != before
    assert _load(catalog, "second").digest != second


def test_a_changed_skill_selects_every_agent_that_uses_it(catalog: Path) -> None:
    (catalog / "skills").mkdir()
    _share(catalog)
    both = {"claim-triage", "second"}
    assert changed_agents(catalog, ["skills/claim-read/SKILL.md"]) == both
    assert changed_agents(catalog, ["evals/skills/claim-read.yaml"]) == both
    assert changed_agents(catalog, ["agents/second/prompt.md"]) == {"second"}
    assert changed_agents(catalog, ["README.md"]) == set()
    assert len(changed_agents(catalog, ["tools/kb.search.yaml"])) == 5


def test_a_shared_skill_change_without_a_new_version_is_refused(tmp_path, catalog) -> None:
    (catalog / "skills").mkdir()
    _share(catalog)

    def git(*args: str) -> None:
        command = ["git", "-C", str(catalog), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*command, *args], check=True, capture_output=True)

    git("init", "-b", "main")
    git("add", "-A")
    git("commit", "-m", "base")
    check_base(_load(catalog, "claim-triage"), "main")
    edit(catalog / "skills/claim-read/SKILL.md", "kısa yanıt", "uzun yanıt")
    with pytest.raises(CatalogError, match="raise the version"):
        check_base(_load(catalog, "claim-triage"), "main")


def test_changed_command_lists_the_agents(catalog: Path, capsys) -> None:
    def git(*args: str) -> None:
        command = ["git", "-C", str(catalog), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*command, *args], check=True, capture_output=True)

    git("init", "-b", "main")
    git("add", "-A")
    git("commit", "-m", "base")
    git("checkout", "-b", "change")
    edit(catalog / "evals/skills/peer-consult.yaml", "para transferi", "havale")
    git("commit", "-am", "change")
    assert main(["--root", str(catalog), "changed", "--base", "main"]) == 0
    assert json.loads(capsys.readouterr().out) == ["claim-coordinator"]
