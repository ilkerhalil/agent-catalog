"""Small CLI for CI: validate every package and print its digests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .evals import docket_manifest, export_evals
from .package import list_packages, load_package


def main() -> int:
    parser = argparse.ArgumentParser(prog="agent-catalog")
    parser.add_argument("command", choices=["check", "digest", "export-evals", "docket-manifest"])
    parser.add_argument("--agents-dir", default=str(Path(__file__).parents[1] / "agents"))
    parser.add_argument("--agent", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--tenant", default="denizbank")
    parser.add_argument("--eval-suite", default="claim-triage-v1")
    args = parser.parse_args()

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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
