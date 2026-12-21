"""Small CLI for CI: validate every package and print its digests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .package import list_packages, load_package


def main() -> int:
    parser = argparse.ArgumentParser(prog="agent-catalog")
    parser.add_argument("command", choices=["check", "digest"])
    parser.add_argument("--agents-dir", default=str(Path(__file__).parents[1] / "agents"))
    parser.add_argument("--agent", default="")
    args = parser.parse_args()

    if args.command == "digest":
        pkg = load_package(args.agents_dir, args.agent)
        print(json.dumps({"agent": pkg["agent"], "version": pkg["version"], "package_digest": pkg["package_digest"], "evals_digest": pkg["evals_digest"]}, ensure_ascii=False))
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
