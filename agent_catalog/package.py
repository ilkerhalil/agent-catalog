"""Load, validate and digest agent packages.

Layout of a package under `agents/<name>/`:

    manifest.yaml   metadata (owner, model, tools, callers ...)
    prompt.md       system prompt
    skills/*/SKILL.md
    references/**   optional reference docs
    evals/cases.yaml golden cases

The package digest covers manifest + prompt + skills + references.  A one-line
change in any of them yields a new digest, so the registry/run record can bind
the exact content to a version.  Eval cases have their own digest so a test
set change is visible without pretending the agent content changed.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import yaml

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
REQUIRED = {
    "agent": str,
    "version": str,
    "owner": str,
    "type": str,
    "risk_level": int,
    "model": str,
    "system_prompt": str,
    "skills": list,
    "tools": list,
    "allowed_callers": list,
}


class PackageError(ValueError):
    """Invalid or missing package."""


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _tree(root: Path, rels: list[str]) -> list[dict[str, str]]:
    files: list[dict[str, str]] = []
    for rel in rels:
        path = root / rel
        if path.is_file():
            files.append({"path": rel, "digest": _sha256_bytes(path.read_bytes())})
    return sorted(files, key=lambda x: x["path"])


def _collect(root: Path, prefixes: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for prefix in prefixes:
        p = root / prefix
        if p.is_file():
            out.append(prefix)
        elif p.is_dir():
            out.extend(str(x.relative_to(root)) for x in sorted(p.rglob("*")) if x.is_file())
    return out


def _digest(files: list[dict[str, str]]) -> str:
    payload = "".join(f"{f['path']}\0{f['digest']}\n" for f in files).encode("utf-8")
    return _sha256_bytes(payload)


def validate_manifest(manifest: Any) -> None:
    if not isinstance(manifest, dict):
        raise PackageError("manifest must be a mapping")
    for key, typ in REQUIRED.items():
        if key not in manifest:
            raise PackageError(f"manifest missing field: {key}")
        if not isinstance(manifest[key], typ) or (typ is int and isinstance(manifest[key], bool)):
            raise PackageError(f"manifest field {key} must be {typ.__name__}")
    if not VERSION_RE.match(manifest["version"]):
        raise PackageError("version must be MAJOR.MINOR.PATCH")
    if manifest["type"] not in {"tanimsal", "kodlu"}:
        raise PackageError("type must be tanimsal or kodlu")
    if not 0 <= manifest["risk_level"] <= 3:
        raise PackageError("risk_level must be 0..3")


def load_package(agents_dir: str | Path, agent: str) -> dict[str, Any]:
    root = Path(agents_dir) / agent
    manifest_path = root / "manifest.yaml"
    if not manifest_path.is_file():
        raise PackageError(f"unknown agent package: {agent}")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    validate_manifest(manifest)

    prompt_path = root / manifest["system_prompt"]
    if not prompt_path.is_file():
        raise PackageError(f"system_prompt not found: {manifest['system_prompt']}")
    prompt = prompt_path.read_text(encoding="utf-8")

    skills: list[dict[str, Any]] = []
    for ref in manifest["skills"]:
        name, _, version = str(ref).partition("@")
        skill_dir = root / "skills" / name
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            raise PackageError(f"skill not found: {ref}")
        skills.append(
            {
                "name": name,
                "version": version or "0.0.0",
                "body": skill_file.read_text(encoding="utf-8"),
                "digest": _sha256_bytes(skill_file.read_bytes()),
            }
        )

    content_files = _tree(root, [manifest["system_prompt"]] + _collect(root, ("skills", "references")))
    if (root / "flow.yaml").is_file():
        content_files.extend(_tree(root, ["flow.yaml"]))
    # Manifest itself is part of the lock too (tools/risk/model are authority).
    content_files.append({"path": "manifest.yaml", "digest": _sha256_bytes(manifest_path.read_bytes())})
    content_files.sort(key=lambda x: x["path"])

    eval_files = _tree(root, _collect(root, ("evals",)))
    cases_path = root / "evals" / "cases.yaml"
    cases = yaml.safe_load(cases_path.read_text(encoding="utf-8")).get("cases", []) if cases_path.is_file() else []

    return {
        "agent": manifest["agent"],
        "version": manifest["version"],
        "owner": manifest["owner"],
        "type": manifest["type"],
        "risk_level": manifest["risk_level"],
        "model": manifest["model"],
        "prompt": prompt,
        "skills": skills,
        "tools": list(manifest["tools"]),
        "allowed_callers": list(manifest["allowed_callers"]),
        "pilot_groups": list(manifest.get("pilot_groups", [])),
        "budget_usd": float(manifest.get("budget_usd", 0.0)),
        "purpose": manifest.get("purpose", ""),
        "data_scopes": list(manifest.get("data_scopes", [])),
        "human_gate": manifest.get("human_gate", ""),
        "package_digest": _digest(content_files),
        "evals_digest": _digest(eval_files),
        "evals": cases,
        "files": content_files,
    }


def list_packages(agents_dir: str | Path) -> list[str]:
    root = Path(agents_dir)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if (p / "manifest.yaml").is_file())
