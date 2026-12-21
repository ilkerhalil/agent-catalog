from __future__ import annotations

import json
import shutil
from pathlib import Path

import jsonschema
import pytest

from agent_catalog.package import PackageError, list_packages, load_package
from agent_catalog.evals import docket_manifest, export_evals
from agent_catalog.flow import FlowError, list_flows, load_flow

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "agents"


def test_package_loads_with_digests_and_cases():
    assert list_packages(AGENTS) == ["claim-coordinator", "claim-taksit", "claim-triage"]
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


def test_flow_loads_digest_changes_and_cycles_are_rejected(tmp_path):
    flow = load_flow(AGENTS, "claim-flow")
    assert flow["name"] == "claim-flow" and flow["entry_agent"] == "claim-triage"
    assert flow["start"] == "triage" and flow["max_steps"] == 4
    assert [s["agent"] for s in flow["steps"]] == ["claim-triage", "claim-taksit"]
    assert [f["name"] for f in list_flows(AGENTS)] == ["claim-flow", "claim-parallel-flow"]
    parallel = load_flow(AGENTS, "claim-parallel-flow")
    assert parallel["entry_agent"] == "claim-coordinator"
    fanout = parallel["steps"][0]
    assert fanout["id"] == "fanout" and fanout["on_success"] == "merge"
    assert [(b["id"], b["agent"]) for b in fanout["parallel"]] == [
        ("triage", "claim-triage"), ("taksit", "claim-taksit")]

    copy = tmp_path / "agents"
    shutil.copytree(AGENTS, copy)
    before = load_package(copy, "claim-triage")["package_digest"]
    flow_path = copy / "claim-triage" / "flow.yaml"
    flow_path.write_text(flow_path.read_text(encoding="utf-8").replace("max_steps: 4", "max_steps: 5"), encoding="utf-8")
    assert load_package(copy, "claim-triage")["package_digest"] != before

    cyclic = copy / "claim-taksit" / "flow.yaml"
    cyclic.write_text("name: loop-flow\nsteps:\n  - id: a\n    agent: claim-triage\n    on_success: b\n  - id: b\n    agent: claim-triage\n    on_success: a\n", encoding="utf-8")
    with pytest.raises(FlowError, match="cycle"):
        load_flow(copy, "loop-flow")
    with pytest.raises(FlowError, match="unknown flow"):
        load_flow(AGENTS, "yok")
    # parallel validation: duplicate branch id, mixing agent/parallel, owner mismatch
    bad = copy / "claim-taksit" / "flow.yaml"
    bad.write_text(
        "name: bad-par\nsteps:\n  - id: f\n    parallel:\n"
        "      - id: x\n        agent: claim-triage\n"
        "      - id: x\n        agent: claim-triage\n", encoding="utf-8")
    with pytest.raises(FlowError, match="duplicate"):
        load_flow(copy, "bad-par")
    bad.write_text(
        "name: bad-mix\nsteps:\n  - id: f\n    agent: claim-triage\n    parallel:\n"
        "      - id: x\n        agent: claim-triage\n", encoding="utf-8")
    with pytest.raises(FlowError, match="cannot mix"):
        load_flow(copy, "bad-mix")
    # unknown transition from a parallel stage
    bad.write_text(
        "name: bad-target\nsteps:\n  - id: f\n    parallel:\n"
        "      - id: x\n        agent: claim-triage\n    on_success: nope\n", encoding="utf-8")
    with pytest.raises(FlowError, match="unknown step"):
        load_flow(copy, "bad-target")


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


def test_migrate_agentteam_export(tmp_path):
    from agent_catalog.migrate import convert_agentteam
    payload = {
        "name": "legacy-destek", "owner": "claims-team", "purpose": "Eski AgentTeam ajanı",
        "risk_level": 1, "tools": ["kb.search"], "prompt": "Eski prompt.",
        "skills": [{"name": "legacy-read", "content": "Kural metni."}],
        "evals": [{"input": "iade kuralı?", "expected": "14 gün"}],
    }
    root = convert_agentteam(payload, tmp_path)
    pkg = load_package(tmp_path, "legacy-destek")
    assert pkg["owner"] == "claims-team" and pkg["tools"] == ["kb.search"]
    assert pkg["skills"][0]["name"] == "legacy-read" and len(pkg["evals"]) == 1
    assert (root / "evals" / "cases.yaml").is_file()


def test_agentteam_poller_ledger_and_dashboard(tmp_path):
    from agent_catalog.migrate import poll_inbox, render_dashboard
    inbox, agents, ledger, dashboard = tmp_path / "inbox", tmp_path / "agents", tmp_path / "m.sqlite", tmp_path / "dash.html"
    inbox.mkdir()
    payload = {"name": "legacy-destek", "owner": "claims-team", "purpose": "Eski ajan", "prompt": "P.",
               "skills": [{"name": "legacy-read", "content": "K."}], "evals": [{"input": "soru", "expected": "ok"}]}
    (inbox / "export1.json").write_text(json.dumps(payload), encoding="utf-8")
    (inbox / "broken.json").write_text("{not json", encoding="utf-8")
    first = poll_inbox(inbox, agents, ledger)
    assert first["migrated"] == 1 and first["failed"] == 1
    second = poll_inbox(inbox, agents, ledger)
    assert second["skipped"] == 1 and second["migrated"] == 0
    payload["purpose"] = "Güncellenmiş ajan"
    (inbox / "export1.json").write_text(json.dumps(payload), encoding="utf-8")
    third = poll_inbox(inbox, agents, ledger)
    assert third["migrated"] == 1  # changed sha256 migrates again
    payload["name"] = "<script>alert(1)</script>"
    (inbox / "export2.json").write_text(json.dumps(payload), encoding="utf-8")
    poll_inbox(inbox, agents, ledger)
    html = render_dashboard(ledger, dashboard).read_text(encoding="utf-8")
    assert "legacy-destek" in html and "migrated:" in html and "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_agentteam_benchmark_comparison(tmp_path):
    from agent_catalog.benchmark import BenchmarkError, compare_results, load_baseline
    equal = compare_results({"a": True, "b": True}, {"a": True, "b": True})
    assert equal["no_worse_than_agentteam"] and equal["delta"] == 0.0
    regress = compare_results({"a": True, "b": False}, {"a": True, "b": True})
    assert not regress["no_worse_than_agentteam"] and regress["regressions"] == ["b"] and regress["delta"] == -0.5
    better = compare_results({"a": True, "b": True}, {"a": True, "b": False})
    assert better["no_worse_than_agentteam"] and better["improvements"] == ["b"]
    with pytest.raises(BenchmarkError):
        compare_results({"a": True}, {})
    path = tmp_path / "baseline.jsonl"
    path.write_text('{"case_id":"a","passed":true}\n{"id":"b","success":false}\n', encoding="utf-8")
    assert load_baseline(path) == {"a": True, "b": False}
    obj = tmp_path / "baseline.json"
    obj.write_text(json.dumps({"results": {"a": True}}), encoding="utf-8")
    assert load_baseline(obj) == {"a": True}


def test_missing_skill_or_unknown_package_fails(tmp_path):
    with pytest.raises(PackageError):
        load_package(tmp_path, "yok")
    copy = tmp_path / "agents"
    shutil.copytree(AGENTS, copy)
    (copy / "claim-triage" / "skills" / "claim-read" / "SKILL.md").unlink()
    with pytest.raises(PackageError):
        load_package(copy, "claim-triage")
