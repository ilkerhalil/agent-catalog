"""The `catalog` command. CI workflows only call these."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from .build import build, check_base, check_store, git_changed
from .convert import convert
from .eval.dataset import build_dataset
from .package import Package, load_package
from .store import Store
from .tools import CatalogError, load_tools, schema_drift


def _names(root: Path, names: list[str]) -> list[str]:
    return names or sorted(p.name for p in (root / "agents").iterdir() if p.is_dir())


def _load(root: Path, name: str) -> Package:
    return load_package(root / "agents" / name, load_tools(root / "tools"))


def _validate(args: argparse.Namespace) -> int:
    root, failed = args.root, False
    tools = load_tools(root / "tools")
    for name in _names(root, args.agent):
        try:
            package = load_package(root / "agents" / name, tools)
            cases = len(build_dataset(package, root / "evals"))
        except CatalogError as exc:
            failed = True
            print(exc, file=sys.stderr)
        else:
            print(f"ok {name} {package.spec['version']} {package.digest} cases={cases}")
    return 1 if failed else 0


def _build(args: argparse.Namespace) -> int:
    for name in _names(args.root, args.agent):
        package = _load(args.root, name)
        if args.base:
            check_base(package, args.base)
        if args.store:
            check_store(package, Store(args.store))
        manifest, archive = build(package, args.out)
        print(f"{name} {package.digest}\n  {manifest}\n  {archive}")
    return 0


def _eval(args: argparse.Namespace) -> int:
    from .release import run_eval

    run_eval(_load(args.root, args.agent), args.root / "evals", args.out,
             sign_key_env=args.sign_key_env)  # fmt: skip
    return 0


def _gate(args: argparse.Namespace) -> int:
    from .release import gate

    store = Store(args.store) if args.store else None
    verdict = gate(_load(args.root, args.agent), args.result, store)
    if args.comment:
        with args.comment.open("a", encoding="utf-8") as out:
            out.write(verdict.comment)
    print(verdict.comment)
    return 0 if verdict.passed else 1


def _release(args: argparse.Namespace) -> int:
    from .release import release

    headers = {"Authorization": f"Bearer {os.environ['REGISTRY_API_KEY']}"}
    with httpx.Client(base_url=os.environ["REGISTRY_URL"], headers=headers, timeout=60) as client:
        for line in release(
            _load(args.root, args.agent),
            args.result,
            Store(args.store),
            registry=client,
            sign_key=os.environ[args.sign_key_env],
            git_commit=args.git_commit,
        ):
            print(line)
    return 0


def _changed(args: argparse.Namespace) -> int:
    """Agents a diff affects, as a JSON list for a CI matrix."""
    agents = set(_names(args.root, []))
    changed: set[str] = set()
    for path in git_changed(args.root, args.base):
        parts = path.split("/")
        if parts[0] in ("agents", "evals") and len(parts) > 2:
            changed.add(parts[1])
        elif parts[0] in ("tools", "catalog_kit") or path in ("uv.lock", "pyproject.toml"):
            changed |= agents
    print(json.dumps(sorted(changed & agents)))
    return 0


def _drift(args: argparse.Namespace) -> int:
    from .mock.client import list_tools

    problems = schema_drift(load_tools(args.root / "tools"), asyncio.run(list_tools(args.url)))
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def _mock(args: argparse.Namespace) -> int:
    import uvicorn

    from .mock.server import create_app

    uvicorn.run(create_app(load_tools(args.root / "tools")), host=args.host, port=args.port)
    return 0


def _convert(args: argparse.Namespace) -> int:
    export = json.loads(args.export.read_text(encoding="utf-8"))
    print(convert(export, args.root, tenant=args.tenant))
    return 0


def parser() -> argparse.ArgumentParser:
    from .mock.server import PORT

    main_parser = argparse.ArgumentParser(prog="catalog")
    main_parser.add_argument("--root", type=Path, default=Path("."), help="catalog directory")
    sub = main_parser.add_subparsers(required=True)

    def command(name: str, func: object, help_: str) -> argparse.ArgumentParser:
        added = sub.add_parser(name, help=help_)
        added.set_defaults(func=func)
        return added

    one = command("validate", _validate, "check packages, tools and test sets")
    one.add_argument("agent", nargs="*")
    one = command("build", _build, "docket manifest and immutable archive")
    one.add_argument("agent", nargs="*")
    one.add_argument("--out", type=Path, default=Path("dist"))
    one.add_argument("--base", help="git ref: same version with other content fails")
    one.add_argument("--store", help="package store: same version with other content fails")
    one = command("eval", _eval, "run the test set with docket-evalkit")
    one.add_argument("agent")
    one.add_argument("--out", type=Path, required=True)
    one.add_argument("--sign-key-env")
    one = command("gate", _gate, "compare with the baseline and write the PR comment")
    one.add_argument("agent")
    one.add_argument("--result", type=Path, required=True)
    one.add_argument("--store")
    one.add_argument("--comment", type=Path, help="append the Markdown report here")
    one = command("release", _release, "store, register, validate and promote")
    one.add_argument("agent")
    one.add_argument("--result", type=Path, required=True)
    one.add_argument("--store", required=True)
    one.add_argument("--sign-key-env", default="EVAL_SIGNING_KEY")
    one.add_argument("--git-commit")
    one = command("changed", _changed, "agents affected since a git ref")
    one.add_argument("--base", required=True)
    one = command("drift", _drift, "compare tools/ with what a real MCP server lists")
    one.add_argument("--url", required=True)
    one = command("mock", _mock, "serve the mock tools over MCP")
    one.add_argument("--host", default="127.0.0.1")
    one.add_argument("--port", type=int, default=PORT)
    one = command("convert", _convert, "AgentTeam export to a package skeleton")
    one.add_argument("export", type=Path)
    one.add_argument("--tenant", required=True)
    return main_parser


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return int(args.func(args))
    except CatalogError as exc:
        print(exc, file=sys.stderr)
    except (ValueError, OSError, KeyError, httpx.HTTPError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
    return 1
