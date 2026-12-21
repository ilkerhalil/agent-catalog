"""Small CLI for CI: validate every package and print its digests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .evals import docket_manifest, export_evals
from .flow import FlowError, list_flows, load_flow
from .migrate import MigrationError, convert_file, poll_inbox, render_dashboard, watch_inbox
from .package import list_packages, load_package


def main() -> int:
    parser = argparse.ArgumentParser(prog="agent-catalog")
    parser.add_argument("command", choices=["check", "digest", "export-evals", "docket-manifest", "import-agentteam",
                                            "migrate-poll", "migrate-dashboard"])
    parser.add_argument("--agents-dir", default=str(Path(__file__).parents[1] / "agents"))
    parser.add_argument("--agent", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--tenant", default="denizbank")
    parser.add_argument("--eval-suite", default="claim-triage-v1")
    parser.add_argument("--inbox", default="")
    parser.add_argument("--ledger", default="")
    parser.add_argument("--interval", type=float, default=10.0)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()

    if args.command in {"migrate-poll", "migrate-dashboard"}:
        if args.command == "migrate-poll":
            if not args.inbox or not args.ledger:
                print("--inbox and --ledger are required")
                return 2
            if args.watch:
                try:
                    watch_inbox(args.inbox, args.agents_dir, args.ledger, args.out or None, interval=args.interval)
                except KeyboardInterrupt:
                    print("poll stopped")
                return 0
            summary = poll_inbox(args.inbox, args.agents_dir, args.ledger)
            if args.out:
                render_dashboard(args.ledger, args.out)
            print(json.dumps(summary, ensure_ascii=False))
            return 1 if summary["failed"] else 0
        if not args.ledger or not args.out:
            print("--ledger and --out are required")
            return 2
        path = render_dashboard(args.ledger, args.out)
        print(f"dashboard -> {path}")
        return 0

    if args.command == "import-agentteam":
        if not args.out:
            print("--out is required (source JSON)")
            return 2
        try:
            root = convert_file(args.out, args.agents_dir)
        except (MigrationError, OSError, ValueError) as exc:
            print(f"migration failed: {exc}")
            return 1
        pkg = load_package(args.agents_dir, root.name)
        print(f"migrated {root.name}@{pkg['version']} {pkg['package_digest'][:19]}… -> {root}")
        return 0

    if args.command == "digest":
        pkg = load_package(args.agents_dir, args.agent)
        print(json.dumps({"agent": pkg["agent"], "version": pkg["version"], "package_digest": pkg["package_digest"], "evals_digest": pkg["evals_digest"]}, ensure_ascii=False))
        return 0

    if args.command in {"export-evals", "docket-manifest"}:
        pkg = load_package(args.agents_dir, args.agent)
        if args.command == "export-evals":
            if not args.out:
                print("--out is required")
                return 2
            path = export_evals(pkg, args.out)
            print(f"exported {len(pkg['evals'])} cases -> {path}")
            return 0
        manifest = docket_manifest(pkg, tenant=args.tenant, eval_suite=args.eval_suite)
        if args.out:
            Path(args.out).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"manifest -> {args.out}")
        else:
            print(json.dumps(manifest, ensure_ascii=False))
        return 0

    names = list_packages(args.agents_dir)
    if not names:
        print("no packages found")
        return 1
    for name in names:
        pkg = load_package(args.agents_dir, name)
        print(f"{name}@{pkg['version']} {pkg['package_digest'][:19]}… evals={len(pkg['evals'])}")
    try:
        flows = list_flows(args.agents_dir)
    except FlowError as exc:
        print(f"flow check failed: {exc}")
        return 1
    for flow in flows:
        print(f"flow {flow['name']} entry={flow['entry_agent']} steps={len(flow['steps'])} max_steps={flow['max_steps']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
