from __future__ import annotations

import json
import shutil
from pathlib import Path

import jsonschema
import pytest

from agent_catalog.package import PackageError, list_packages, load_package
from agent_catalog.evals import docket_manifest, export_evals

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "agents"


def test_package_loads_with_digests_and_cases():
    assert list_packages(AGENTS) == ["claim-taksit", "claim-triage"]
    pkg = load_package(AGENTS, "claim-triage")
    assert pkg["agent"] == "claim-triage"
    assert pkg["package_digest"].startswith("sha256:")
    assert len(pkg["package_digest"]) == 71
    assert pkg["evals_digest"] != pkg["package_digest"]
    assert any(s["name"] == "claim-read" for s in pkg["skills"])
    assert "card.ekstre_getir" in pkg["tools"]
    assert len(pkg["evals"]) == 3
    schema = json.loads((ROOT / "contracts" / "agent-package.schema.json").read_text(encoding="utf-8"))
    manifest = __import__("yaml").safe_load((AGENTS / "claim-triage" / "manifest.yaml").read_text(encoding="utf-8"))
    jsonschema.validate(manifest, schema)


def test_prompt_or_skill_change_changes_the_digest(tmp_path):
    copy = tmp_path / "agents"
    shutil.copytree(AGENTS, copy)
    before = load_package(copy, "claim-triage")
    prompt = copy / "claim-triage" / "prompt.md"
    prompt.write_text(prompt.read_text(encoding="utf-8") + "\nBir cümle daha.\n", encoding="utf-8")
    after_prompt = load_package(copy, "claim-triage")
    assert after_prompt["package_digest"] != before["package_digest"]
    assert after_prompt["evals_digest"] == before["evals_digest"]

    skill = copy / "claim-triage" / "skills" / "claim-read" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\n- ek kural\n", encoding="utf-8")
    after_skill = load_package(copy, "claim-triage")
    assert after_skill["package_digest"] != after_prompt["package_digest"]


def test_export_evals_and_docket_manifest(tmp_path):
    pkg = load_package(AGENTS, "claim-triage")
    out = export_evals(pkg, tmp_path / "cases.jsonl")
    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 3
    assert lines[0]["id"] == "ekstre-borcu" and lines[0]["suite"] == "regression-core"
    assert "12.450 TL" in lines[0]["expected"]["contains"]
    assert lines[0]["expected"]["not_contains"]
    manifest = docket_manifest(pkg, tenant="denizbank")
    assert manifest["agent"] == "claim-triage" and manifest["tenant"] == "denizbank"
    assert manifest["owner"] == "claims-team"
    assert manifest["evals"]["suite"] == "claim-triage-v1"
    assert manifest["evals"]["must_pass"] == ["regression-core"]
    assert manifest["model_policy"]["primary"] == pkg["model"]
    assert manifest["skills"] == ["claim-read"]  # docket stores skill names, not @version
    assert manifest["allowed_callers"] == pkg["allowed_callers"]
    assert len(manifest["purpose"]) >= 10
    assert manifest["content_digest"] == pkg["package_digest"]
    assert manifest["skill_digests"] == {"claim-read": pkg["skills"][0]["digest"]}


def test_missing_skill_or_unknown_package_fails(tmp_path):
    with pytest.raises(PackageError):
        load_package(tmp_path, "yok")
    copy = tmp_path / "agents"
    shutil.copytree(AGENTS, copy)
    (copy / "claim-triage" / "skills" / "claim-read" / "SKILL.md").unlink()
    with pytest.raises(PackageError):
        load_package(copy, "claim-triage")
