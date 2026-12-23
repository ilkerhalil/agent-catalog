"""Release gate and the main-branch release against a real docket registry and PostgreSQL."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import psycopg
import pytest
from conftest import ROOT, edit, free_port
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from catalog_kit.cli import main
from catalog_kit.package import load_package
from catalog_kit.release import gate
from catalog_kit.store import Store
from catalog_kit.tools import load_tools, schema_hash

ADMIN_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:dev@127.0.0.1:55432/postgres")
SIGN_KEY = "test-only-eval-signing-key-0123456789"
AGENT = "statement-summary"


def _key_pair(tmp_path: Path) -> Path:
    """<tmp>/ci-1.key stays with CI; docket gets the folder with ci-1.pub only."""
    key, public = Ed25519PrivateKey.generate(), tmp_path / "public"
    public.mkdir()
    (tmp_path / "ci-1.key").write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    (public / "ci-1.pub").write_bytes(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    return public


@pytest.fixture
def registry(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[httpx.Client]:
    with psycopg.connect(ADMIN_DB, autocommit=True) as db:
        db.execute("DROP DATABASE IF EXISTS agent_catalog WITH (FORCE)")
        db.execute("CREATE DATABASE agent_catalog")
    port = free_port()
    keys = {"test-ci-key": {"actor": "ci", "roles": ["publisher"], "tenants": ["kartlar"]}}
    env = os.environ | {
        "DATABASE_URL": ADMIN_DB.rsplit("/", 1)[0] + "/agent_catalog",
        "REGISTRY_ENV_FILE": "",
        "REGISTRY_API_KEYS": json.dumps(keys),
        "REGISTRY_SIGNING_KEY": "test-only-manifest-signing-key-012345",
        "EVAL_SIGNING_KEY": SIGN_KEY,
        "EVAL_SIGNING_KEY_ID": "default",
        "EVAL_REQUIRE_ATTESTATION": "true",
    }
    if getattr(request, "param", None) == "ed25519":
        env["EVAL_PUBLIC_KEYS_DIR"] = str(_key_pair(tmp_path))
    subprocess.run(
        [sys.executable, "-m", "agent_registry.cli", "init-db"],
        env=env, check=True, capture_output=True, cwd=tmp_path,
    )  # fmt: skip
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "agent_registry.api:app", "--port", str(port)],
        env=env, cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    client = httpx.Client(
        base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer test-ci-key"}
    )
    try:
        for _ in range(200):
            try:
                if client.get("/healthz").is_success:
                    break
            except httpx.TransportError:
                time.sleep(0.05)
        _approve_catalogs(client)
        yield client
    finally:
        client.close()
        server.terminate()
        server.wait(timeout=10)


def _approve_catalogs(client: httpx.Client) -> None:
    """What the platform's security team does once in docket before anything can be promoted."""
    tools = load_tools(ROOT / "tools")
    tool = tools["card.get_statement"]
    entries = {
        "teams/claims-team": {"on_call": "claims-on-call", "allowed_scopes": ["cards:read"]},
        "models/kurum-ici-llm@2026-09": {
            "provider": "on-prem",
            "version": "2026-09",
            "released_at": "2026-09-01",
        },
        "tools/card.get_statement": {
            "owner": "claims-team",
            "schema_hash": schema_hash(tool["name"], tool["description"], tool["input_schema"]),
            "required_scopes": tool["required_scopes"],
        },
    }
    for path, body in entries.items():
        client.put(f"/v1/catalogs/{path}", json=body).raise_for_status()


@pytest.fixture
def pipeline(catalog: Path, mock_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The CI steps through the CLI, as the workflows call them."""
    monkeypatch.setenv("MOCK_URL", mock_url)
    monkeypatch.setenv("EVAL_EXECUTOR", "fake_executor:make")
    monkeypatch.setenv("FAKE_CATALOG", str(catalog))
    monkeypatch.setenv("EVAL_SIGNING_KEY", SIGN_KEY)

    class Pipeline:
        result = tmp_path / "result.json"
        store = tmp_path / "store"
        comment = tmp_path / "comment.md"

        def run(self, *args: str) -> int:
            return main(["--root", str(catalog), *args])

        def evaluate(self) -> None:
            assert self.run("eval", AGENT, "--out", str(self.result),
                            "--sign-key-env", "EVAL_SIGNING_KEY") == 0  # fmt: skip

        def gate(self) -> int:
            return self.run("gate", AGENT, "--result", str(self.result),
                            "--store", str(self.store), "--comment", str(self.comment))  # fmt: skip

        def release(self, url: str) -> int:
            monkeypatch.setenv("REGISTRY_URL", url)
            monkeypatch.setenv("REGISTRY_API_KEY", "test-ci-key")
            return self.run("release", AGENT, "--result", str(self.result),
                            "--store", str(self.store))  # fmt: skip

        def set_baseline(self) -> None:
            store = Store(str(self.store))
            store.put(f"baselines/kartlar/{AGENT}/result.json", self.result.read_bytes())
            cases = self.result.with_suffix(".cases.jsonl").read_bytes()
            store.put(f"baselines/kartlar/{AGENT}/result.cases.jsonl", cases)

        def break_prompt(self) -> None:
            folder = catalog / "agents" / AGENT
            edit(folder / "prompt.md", "`card.get_statement`", "araç")
            edit(folder / "agent.yaml", "version: 1.1.0", "version: 1.2.0")

    return Pipeline()


def _url(client: httpx.Client) -> str:
    return str(client.base_url).rstrip("/")


def _versions(client: httpx.Client) -> list[dict]:
    response = client.get(f"/v1/agents/kartlar/{AGENT}/versions")
    return response.json()["versions"] if response.is_success else []


def test_a_good_version_is_registered_validated_and_promoted(pipeline, registry, capsys) -> None:
    pipeline.evaluate()
    assert pipeline.release(_url(registry)) == 0, capsys.readouterr().err
    [version] = _versions(registry)
    assert version["semver"] == "1.1.0" and version["state"] != "draft"
    assert Store(str(pipeline.store)).get(f"baselines/kartlar/{AGENT}/result.json")
    out = capsys.readouterr().out
    assert "promote test (0%)" in out and "promote pilot (0%)" in out
    resolve = registry.get(f"/v1/agents/kartlar/{AGENT}/resolve", params={"env": "pilot"})
    assert resolve.status_code == 200, resolve.text
    assert pipeline.release(_url(registry)) == 0  # running the job again changes nothing
    assert len(_versions(registry)) == 1


@pytest.mark.parametrize("registry", ["ed25519"], indirect=True)
def test_evidence_signed_with_a_private_key_that_docket_never_sees(
    pipeline, registry, tmp_path, monkeypatch, capsys
) -> None:
    key = ["--sign-ed25519-key", str(tmp_path / "ci-1.key"), "--sign-kid", "ci-1"]
    result = ["--result", str(pipeline.result), "--store", str(pipeline.store)]
    assert pipeline.run("eval", AGENT, "--out", str(pipeline.result), *key) == 0
    monkeypatch.setenv("REGISTRY_URL", _url(registry))
    monkeypatch.setenv("REGISTRY_API_KEY", "test-ci-key")
    assert pipeline.run("release", AGENT, *result, *key) == 0, capsys.readouterr().err
    pipeline.evaluate()  # the shared key is no longer good enough
    assert pipeline.run("release", AGENT, *result, *key) == 1


def test_a_broken_pr_cannot_be_released(pipeline, registry, capsys) -> None:
    pipeline.evaluate()
    assert pipeline.release(_url(registry)) == 0, capsys.readouterr().err
    pipeline.break_prompt()
    pipeline.evaluate()
    assert pipeline.gate() == 1
    comment = pipeline.comment.read_text()
    assert "Broken: summary" in comment and "Release blocked" in comment
    assert "tool_called: card.get_statement was not called" in comment
    assert pipeline.release(_url(registry)) == 1
    assert [v["semver"] for v in _versions(registry)] == ["1.1.0"]
    published = Store(str(pipeline.store)).get(f"versions/kartlar/{AGENT}/1.2.0")
    assert published is None


def test_a_hand_edited_score_fails_the_signature_check(pipeline, registry, capsys) -> None:
    pipeline.break_prompt()
    pipeline.evaluate()
    evidence = json.loads(pipeline.result.read_text())
    evidence["success_rate"] = 1.0
    evidence["suites"]["regression-core"] |= {"success_rate": 1.0, "passed": True}
    pipeline.result.write_text(json.dumps(evidence))
    assert pipeline.release(_url(registry)) == 1
    assert "attestation does not cover this payload" in capsys.readouterr().err
    assert _versions(registry) == []

    unsigned = {k: v for k, v in evidence.items() if k != "attestation"}
    pipeline.result.write_text(json.dumps(unsigned))
    assert pipeline.release(_url(registry)) == 1
    assert "not signed" in capsys.readouterr().err


def test_a_previously_passing_case_blocks_even_with_an_equal_average(pipeline, catalog) -> None:
    pipeline.evaluate()
    pipeline.set_baseline()
    assert pipeline.gate() == 0
    cases = pipeline.result.with_suffix(".cases.jsonl")
    rows = [json.loads(line) for line in cases.read_text().splitlines()]
    # Baseline: only the second case passed. Now: only the first. Same average.
    old = [dict(rows[0], passed=False, error="x"), rows[1]]
    new = [rows[0], dict(rows[1], passed=False, error="boom")]
    evidence = json.loads(pipeline.result.read_text()) | {"success_rate": 0.5}
    pipeline.result.write_text(json.dumps(evidence))
    store = Store(str(pipeline.store))
    key = f"baselines/kartlar/{AGENT}"
    store.put(f"{key}/result.json", json.dumps(evidence).encode())
    store.put(f"{key}/result.cases.jsonl", "\n".join(map(json.dumps, old)).encode())
    cases.write_text("\n".join(map(json.dumps, new)))
    edit(catalog / "agents" / AGENT / "agent.yaml", "min_success_rate: 0.9", "min_success_rate: 0")
    edit(catalog / "agents" / AGENT / "agent.yaml", "- regression-core", "- core")
    package = load_package(catalog / "agents" / AGENT, load_tools(catalog / "tools"))
    evidence["package_digest"] = package.digest
    evidence["suites"]["core"] = {"passed": True}
    pipeline.result.write_text(json.dumps(evidence))
    verdict = gate(package, pipeline.result, store)
    assert any("cases that used to pass now fail: ['refuse-other']" in r for r in verdict.reasons)
    assert not any("success_rate" in r for r in verdict.reasons)
    assert "Fixed: summary" in verdict.comment and "cost 0.0020 USD" in verdict.comment


def test_a_removed_case_blocks_and_a_changed_test_set_is_flagged(pipeline, catalog) -> None:
    pipeline.evaluate()
    pipeline.set_baseline()
    cases = catalog / "evals" / AGENT / "cases.jsonl"
    cases.write_text("".join(cases.read_text().splitlines(keepends=True)[:-1]))
    edit(catalog / "evals" / AGENT / "checks.yaml", "  refuse-other:", "  summary-unused:")
    text = (catalog / "evals" / AGENT / "checks.yaml").read_text().split("  summary-unused:")[0]
    (catalog / "evals" / AGENT / "checks.yaml").write_text(text)
    pipeline.evaluate()
    assert pipeline.gate() == 1
    comment = pipeline.comment.read_text()
    assert "were not executed: ['refuse-other']" in comment
    assert "test set or its checks changed" in comment
