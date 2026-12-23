"""Eval run, release gate, PR comment and release to docket."""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from docket.eval_attestation import EvalAttestationError, verify_attestation
from docket.signers import Signer
from docket_evalkit import cli as evalkit
from docket_evalkit.regression import compare
from docket_evalkit.result import evidence_note, load_cases

from .build import publish
from .eval.box import MAX_ATTEMPTS
from .eval.dataset import build_dataset
from .manifest import docket_manifest
from .mock.server import serve
from .package import Package
from .store import Store
from .tools import CatalogError, load_tools

# Bump only when a check changes meaning: evalkit refuses to compare across harness versions.
HARNESS_VERSION = "catalog-kit-2"
MAX_DROP = 0.02


def cases_path(result: Path) -> Path:
    return result.with_suffix(".cases.jsonl")


def run_eval(
    package: Package,
    evals_dir: Path,
    result: Path,
    *,
    sign_key_env: str | None = None,
    sign_ed25519: tuple[str, str] | None = None,
    workers: int = 4,
) -> None:
    """Run `docket-evalkit run` for one package. Writes <result> and <result>.cases.jsonl."""
    result.parent.mkdir(parents=True, exist_ok=True)
    dataset = result.with_suffix(".dataset.jsonl")
    rows = build_dataset(package, evals_dir)
    dataset.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    spec = package.spec
    timeout = spec["limits"]["max_seconds"]
    os.environ |= {
        "EVAL_TENANT": spec["tenant"],
        "EVAL_AGENT": package.name,
        "EVAL_PACKAGE_DIGEST": package.digest,
        "EVAL_PACKAGE_PATH": str(package.path.resolve()),
    }
    argv = [
        "run",
        f"--dataset={dataset}",
        f"--name={spec['evals']['suite']}",
        f"--suite={spec['evals']['suite']}",
        "--target=catalog_kit.eval:run",
        f"--harness-version={HARNESS_VERSION}",
        f"--threshold={spec['evals']['min_success_rate']}",
        f"--timeout={MAX_ATTEMPTS * (timeout + 30)}",
        f"--workers={workers}",
        f"--package-digest={package.digest}",
        f"--out={result}",
    ]
    if sign_key_env:
        argv.append(f"--sign-key-env={sign_key_env}")
    if sign_ed25519:
        argv += [f"--sign-ed25519-key={sign_ed25519[0]}", f"--sign-kid={sign_ed25519[1]}"]
    given = os.environ.get("MOCK_URL")
    tools = load_tools(package.path.parents[1] / "tools")
    with contextlib.nullcontext(given) if given else serve(tools) as mock_url:
        os.environ["MOCK_URL"] = mock_url
        try:
            if evalkit.main(argv) != 0:
                raise CatalogError([f"{package.name}: docket-evalkit run failed"])
        finally:
            if not given:
                del os.environ["MOCK_URL"]


@dataclass
class Gate:
    reasons: list[str]
    comment: str

    @property
    def passed(self) -> bool:
        return not self.reasons


def _rows(text: str) -> dict[str, dict[str, Any]]:
    return {r["case_id"]: r for r in map(json.loads, filter(None, text.splitlines()))}


def _totals(rows: dict[str, dict[str, Any]]) -> tuple[float, float]:
    cost = sum((r.get("output") or {}).get("cost_usd", 0.0) for r in rows.values())
    return cost, sum(r.get("latency_ms", 0.0) for r in rows.values()) / 1000


def baseline_key(package: Package, name: str) -> str:
    return f"baselines/{package.spec['tenant']}/{package.name}/{name}"


def _failing(row: dict[str, Any], trace_url: str | None) -> str:
    note = evidence_note({"trace_id": row.get("trace_id")}, trace_url)
    return f"- `{row['case_id']}`: {str(row['error'])[:300]}" + (f" ({note})" if note else "")


def gate(package: Package, result: Path, store: Store | None, trace_url: str | None = None) -> Gate:
    """May this package be released with this eval result?"""
    current = json.loads(result.read_text(encoding="utf-8"))
    rows = _rows(cases_path(result).read_text(encoding="utf-8"))
    evals = package.spec["evals"]
    reasons = []
    if current.get("package_digest") != package.digest:
        reasons.append("the eval result belongs to a different package content")
    passed = sum(r["passed"] for r in rows.values())
    if (
        current["total_cases"] != len(rows)
        or round(passed / len(rows), 6) != current["success_rate"]
    ):
        reasons.append("the per-case results do not add up to the reported success_rate")
    if current["success_rate"] < evals["min_success_rate"]:
        reasons.append(
            f"success_rate {current['success_rate']:.3f} < required {evals['min_success_rate']}"
        )
    for suite in evals.get("must_pass", []):
        if not current["suites"].get(suite, {}).get("passed"):
            reasons.append(f"required suite failed: {suite}")

    lines = [
        f"## {package.name} {package.spec['version']}",
        f"{passed}/{len(rows)} cases passed, digest `{package.digest[:19]}`",
    ]
    old = store.get(baseline_key(package, "result.json")) if store else None
    old_cases = store.get(baseline_key(package, "result.cases.jsonl")) if store else None
    if old is None or old_cases is None:
        lines.append("No baseline yet: nothing to compare with.")
    else:
        baseline = json.loads(old)
        old_rows = _rows(old_cases.decode())
        report = compare(
            baseline,
            current,
            max_drop=MAX_DROP,
            baseline_cases={i: r["passed"] for i, r in old_rows.items()},
            current_cases=load_cases(cases_path(result)),
            # New cases are welcome; removed or newly failing ones are still refused.
            allow_dataset_change=True,
        )
        reasons += report.reasons
        cost, seconds = _totals(rows)
        old_cost, old_seconds = _totals(old_rows)
        lines += [
            f"success_rate {baseline['success_rate']:.3f} -> {current['success_rate']:.3f}",
            f"cost {cost:.4f} USD ({cost - old_cost:+.4f}), "
            f"duration {seconds:.1f}s ({seconds - old_seconds:+.1f}s)",
            f"Fixed: {', '.join(report.fixed) or 'none'}",
            f"Broken: {', '.join(report.new_failures) or 'none'}",
        ]
        if baseline["dataset_hash"] != current["dataset_hash"]:
            lines.append("**The test set or its checks changed since the baseline.**")
    failing = [r for r in rows.values() if not r["passed"]]
    if failing:
        lines.append("### Failing cases")
        lines += [_failing(row, trace_url) for row in failing]
    if reasons:
        lines.append("### Release blocked")
        lines += [f"- {reason}" for reason in reasons]
    return Gate(reasons, "\n".join(lines) + "\n")


def _call(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    response = client.request(method, url, **kwargs)
    if response.is_error and response.status_code not in (404, 409):
        raise CatalogError([f"docket {method} {url}: {response.status_code} {response.text}"])
    return response


def release(
    package: Package,
    result: Path,
    store: Store,
    *,
    registry: httpx.Client,
    signer: Signer,
    git_commit: str | None = None,
    deployments: tuple[tuple[str, int], ...] = (("test", 0), ("pilot", 10)),
) -> list[str]:
    """Publish the package, register, validate and promote it. Returns what happened."""
    evidence = json.loads(result.read_text(encoding="utf-8"))
    try:
        verify_attestation(evidence, signer, required=True)
    except EvalAttestationError as exc:
        raise CatalogError([f"{package.name}: {exc}"]) from exc
    verdict = gate(package, result, store)
    if not verdict.passed:
        raise CatalogError([f"{package.name}: {reason}" for reason in verdict.reasons])
    manifest = docket_manifest(package)
    spec = package.spec
    agent = f"/v1/agents/{spec['tenant']}/{package.name}"
    version = f"{agent}/versions/{spec['version']}"
    log = [f"stored {publish(package, store)}"]

    if _call(registry, "GET", agent).status_code == 404:
        body = {"name": package.name, "tenant": spec["tenant"]}
        body |= {"owner_team": spec["owner"], "purpose": spec["purpose"]}
        _call(registry, "POST", "/v1/agents", json=body).raise_for_status()
    body = {"manifest": manifest.model_dump(mode="json", exclude_none=True)}
    created = _call(registry, "POST", f"{agent}/versions", json=body | {"git_commit": git_commit})
    state = "draft"
    if created.status_code == 409:
        listing = _call(registry, "GET", f"{agent}/versions").json()["versions"]
        found = next((v for v in listing if v["semver"] == spec["version"]), None)
        if not found or found["manifest_hash"] != manifest.sha256():
            raise CatalogError(
                [f"{package.name}: docket has another version {spec['version']}: {created.text}"]
            )
        state = found["state"]
    else:
        created.raise_for_status()
    if state == "draft":
        _call(registry, "POST", f"{version}:validate", json=evidence).raise_for_status()
        log.append("validated")
    active = {
        row["env"]: row["semver"]
        for row in _call(registry, "GET", f"{agent}/deployments")
        .raise_for_status()
        .json()["active"]
    }
    for env, weight in deployments:
        if active.get(env) == spec["version"]:
            log.append(f"promote {env}: already active")
            continue
        if env not in active:
            weight = 0  # a canary needs a version that serves the rest of the traffic
        body = {"env": env, "canary_weight": weight}
        response = _call(registry, "POST", f"{version}:promote", json=body)
        if response.is_error:
            raise CatalogError([f"{package.name}: promote to {env} refused: {response.text}"])
        log.append(f"promote {env} ({weight}%): {response.text}")

    store.put(baseline_key(package, "result.json"), result.read_bytes())
    store.put(baseline_key(package, "result.cases.jsonl"), cases_path(result).read_bytes())
    return log
