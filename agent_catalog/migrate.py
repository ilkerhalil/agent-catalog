"""AgentTeam export -> agent package migrator (CHARTER / legacy JSON).

Accepts a small, documented JSON shape so teams can migrate without the platform team:
`{name, owner, purpose, model?, risk_level?, prompt, skills:[{name, content}], tools,
allowed_callers, evals:[{input, expected}], references?: {...}}`.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

SAFE_RE = re.compile(r"^[a-z][a-z0-9-]{2,62}$")


class MigrationError(ValueError):
    pass


def convert_agentteam(payload: dict[str, Any], out_dir: str | Path, *, version: str = "1.0.0") -> Path:
    name = str(payload.get("name") or "").strip()
    if not SAFE_RE.match(name):
        raise MigrationError(f"invalid agent name: {name!r}")
    prompt = str(payload.get("prompt") or payload.get("system_prompt") or "").strip()
    if not prompt:
        raise MigrationError("prompt is required")
    skills = payload.get("skills") or []
    if not isinstance(skills, list) or not skills:
        raise MigrationError("at least one skill is required")
    root = Path(out_dir) / name
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "agent": name,
        "version": version,
        "owner": str(payload.get("owner") or "migrated-team"),
        "purpose": str(payload.get("purpose") or "AgentTeam'dan taşınan ajan"),
        "type": "tanimsal",
        "risk_level": int(payload.get("risk_level", 0)),
        "model": str(payload.get("model") or "kurum-ici-llm@2026-09"),
        "system_prompt": "prompt.md",
        "skills": [],
        "tools": list(payload.get("tools") or []),
        "allowed_callers": list(payload.get("allowed_callers") or ["platform-api"]),
        "budget_usd": float(payload.get("budget_usd", 0.05)),
    }
    (root / "prompt.md").write_text(prompt + "\n", encoding="utf-8")
    for skill in skills:
        sname = str(skill.get("name") or "")
        if not SAFE_RE.match(sname):
            raise MigrationError(f"invalid skill name: {sname!r}")
        sversion = str(skill.get("version") or "1.0")
        manifest["skills"].append(f"{sname}@{sversion}")
        sdir = root / "skills" / sname
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(str(skill.get("content") or "") + "\n", encoding="utf-8")
    refs = payload.get("references") or {}
    if isinstance(refs, dict) and refs:
        rdir = root / "references"
        rdir.mkdir(exist_ok=True)
        for filename, content in refs.items():
            safe = Path(str(filename)).name
            (rdir / safe).write_text(str(content) + "\n", encoding="utf-8")
    cases = payload.get("evals") or []
    (root / "evals").mkdir(exist_ok=True)
    (root / "evals" / "cases.yaml").write_text(
        yaml.safe_dump({"cases": [{"input": c.get("input", ""), "expected": c.get("expected")} for c in cases]},
                       allow_unicode=True, sort_keys=False), encoding="utf-8")
    (root / "manifest.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return root


def convert_file(src: str | Path, agents_dir: str | Path) -> Path:
    return convert_agentteam(json.loads(Path(src).read_text(encoding="utf-8")), agents_dir)


def _connect(ledger_path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(ledger_path))
    con.row_factory = sqlite3.Row
    con.execute(
        """CREATE TABLE IF NOT EXISTS migration (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            source_sha256 TEXT NOT NULL,
            agent TEXT NOT NULL,
            version TEXT,
            package_digest TEXT,
            status TEXT NOT NULL,
            error TEXT,
            migrated_at TEXT NOT NULL,
            UNIQUE(source, source_sha256, agent)
        )"""
    )
    con.commit()
    return con


def poll_inbox(inbox: str | Path, agents_dir: str | Path, ledger_path: str | Path,
               *, version: str = "1.0.0") -> dict[str, Any]:
    """Scan an AgentTeam export drop-box once; convert new/changed files and record the outcome.

    The inbox is the adapter point: an AgentTeam export job (or webhook-to-file bridge) can drop
    `<id>.json` files here; unchanged files are skipped by sha256.
    """
    from .package import load_package

    root = Path(inbox)
    root.mkdir(parents=True, exist_ok=True)
    con = _connect(ledger_path)
    summary = {"migrated": 0, "skipped": 0, "failed": 0, "agents": []}
    try:
        for path in sorted(root.glob("*.json")):
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            try:
                payload = json.loads(data.decode("utf-8"))
            except ValueError as exc:
                now = datetime.now(UTC).isoformat()
                con.execute(
                    "INSERT OR IGNORE INTO migration (source,source_sha256,agent,status,error,migrated_at) VALUES (?,?,?,?,?,?)",
                    (path.name, digest, path.stem, "failed", f"invalid json: {exc}", now),
                )
                con.commit()
                summary["failed"] += 1
                summary["agents"].append({"source": path.name, "agent": path.stem, "status": "failed"})
                continue
            items = payload.get("agents") if isinstance(payload, dict) and isinstance(payload.get("agents"), list) else [payload]
            for item in items:
                if not isinstance(item, dict):
                    summary["failed"] += 1
                    continue
                agent = str(item.get("name") or path.stem).strip()
                exists = con.execute(
                    "SELECT 1 FROM migration WHERE source=? AND source_sha256=? AND agent=? AND status='migrated'",
                    (path.name, digest, agent),
                ).fetchone()
                if exists:
                    summary["skipped"] += 1
                    summary["agents"].append({"source": path.name, "agent": agent, "status": "skipped"})
                    continue
                now = datetime.now(UTC).isoformat()
                try:
                    pkg_dir = convert_agentteam(item, agents_dir, version=version)
                    pkg = load_package(agents_dir, pkg_dir.name)
                    con.execute(
                        "INSERT OR REPLACE INTO migration (source,source_sha256,agent,version,package_digest,status,error,migrated_at) VALUES (?,?,?,?,?,?,?,?)",
                        (path.name, digest, pkg["agent"], pkg["version"], pkg["package_digest"], "migrated", None, now),
                    )
                    summary["migrated"] += 1
                    summary["agents"].append({"source": path.name, "agent": pkg["agent"], "status": "migrated",
                                              "package_digest": pkg["package_digest"]})
                except Exception as exc:  # noqa: BLE001 - one bad export must not stop the batch
                    con.execute(
                        "INSERT OR REPLACE INTO migration (source,source_sha256,agent,status,error,migrated_at) VALUES (?,?,?,?,?,?)",
                        (path.name, digest, agent, "failed", str(exc)[:300], now),
                    )
                    summary["failed"] += 1
                    summary["agents"].append({"source": path.name, "agent": agent, "status": "failed", "error": str(exc)[:200]})
                con.commit()
    finally:
        con.close()
    return summary


def ledger_rows(ledger_path: str | Path) -> list[dict[str, Any]]:
    if not Path(ledger_path).is_file():
        return []
    con = _connect(ledger_path)
    try:
        rows = con.execute("SELECT * FROM migration ORDER BY id DESC").fetchall()
        return [dict(row) for row in rows]
    finally:
        con.close()


def render_dashboard(ledger_path: str | Path, out_path: str | Path, *, title: str = "AgentTeam migration") -> Path:
    """Write a static, escaped HTML migration dashboard from the ledger."""
    rows = ledger_rows(ledger_path)
    counts = {key: sum(1 for r in rows if r["status"] == key) for key in ("migrated", "failed", "skipped")}
    body_rows = []
    for r in rows:
        cells = [
            r["source"], r["agent"], r["version"] or "", r["status"],
            r["package_digest"] or "", r["error"] or "", r["migrated_at"],
        ]
        body_rows.append("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in cells) + "</tr>")
    doc = f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font-family:system-ui,sans-serif;margin:24px;background:#f4faf8;color:#0e4d45}}table{{border-collapse:collapse;width:100%;background:#fff}}th,td{{border:1px solid #cfe3df;padding:6px 8px;text-align:left;font-size:13px}}th{{background:#90e0d0}}.cards{{display:flex;gap:12px;margin:12px 0}}.card{{background:#fff;border:1px solid #cfe3df;padding:10px 16px;border-radius:6px}}</style>
</head><body><h1>{html.escape(title)}</h1>
<div class="cards"><div class="card">migrated: {counts['migrated']}</div><div class="card">failed: {counts['failed']}</div><div class="card">skipped: {counts['skipped']}</div></div>
<table><thead><tr><th>source</th><th>agent</th><th>version</th><th>status</th><th>package_digest</th><th>error</th><th>migrated_at</th></tr></thead>
<tbody>{''.join(body_rows) or '<tr><td colspan="7">no migrations yet</td></tr>'}</tbody></table>
</body></html>
"""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(doc, encoding="utf-8")
    return target


def watch_inbox(inbox: str | Path, agents_dir: str | Path, ledger_path: str | Path,
                dashboard_path: str | Path | None = None, *, interval: float = 10.0,
                once: bool = False) -> None:
    """Blocking poller loop; Ctrl-C or one-shot (`once=True`) exits."""
    while True:
        poll_inbox(inbox, agents_dir, ledger_path)
        if dashboard_path:
            render_dashboard(ledger_path, dashboard_path)
        if once:
            return
        time.sleep(max(1.0, interval))
