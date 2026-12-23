"""The `catalog` command. CI workflows only call these."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx
from docket.signers import Ed25519Signer, HmacSigner, Signer

from .build import build, check_base, check_store, git_changed
from .changes import changed_agents
from .convert import convert
from .eval.dataset import build_dataset
from .failure import PlatformSource, draft_case, patch
from .judges import below, exam, load_judge, model_judge
from .live import finished_runs, live_rules, select
from .manifest import docket_manifest
from .package import Package, load_package
from .store import Store
from .templates import TEMPLATES, new_agent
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
            docket_manifest(package)
            cases = len(build_dataset(package, root / "evals"))
        except CatalogError as exc:
            failed = True
            print(exc, file=sys.stderr)
        else:
            print(f"ok {name} {package.spec['version']} {package.digest} cases={cases}")
    return 1 if failed else 0


def _exam(args: argparse.Namespace) -> int:
    folder = args.root / "judges"
    record = exam(folder, args.judge, model_judge(), workers=args.workers)
    judge = load_judge(folder, args.judge)
    print(f"{args.judge} ({record['model']}), 95% interval:")
    for key, label in (("caught", "failing examples caught"), ("passed", "good examples passed")):
        low, high = record["interval"][key]
        need = judge.thresholds[key]
        print(f"  {label}: {record[key]:.2f} [{low:.2f}, {high:.2f}], threshold {need:.2f}")
    reasons = below(judge, record)
    for reason in reasons:
        print(f"below the threshold: {reason}")
    if record["synthetic"]:
        print("SYNTHETIC examples: this exam tests the machinery and does not allow CI use")
    return 1 if reasons else 0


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


def _ed25519(args: argparse.Namespace) -> tuple[str, str] | None:
    if bool(args.sign_ed25519_key) != bool(args.sign_kid):
        raise CatalogError(["--sign-ed25519-key and --sign-kid go together"])
    return (args.sign_ed25519_key, args.sign_kid) if args.sign_kid else None


def _eval(args: argparse.Namespace) -> int:
    from .release import run_eval

    run_eval(_load(args.root, args.agent), args.root / "evals", args.out,
             sign_key_env=args.sign_key_env, sign_ed25519=_ed25519(args),
             workers=args.workers)  # fmt: skip
    return 0


def _gate(args: argparse.Namespace) -> int:
    from .release import gate

    store = Store(args.store) if args.store else None
    build_dataset(_load(args.root, args.agent), args.root / "evals")  # refuses a stale judge
    verdict = gate(_load(args.root, args.agent), args.result, store,
                   os.environ.get("EVAL_TRACE_URL"))  # fmt: skip
    if args.comment:
        with args.comment.open("a", encoding="utf-8") as out:
            out.write(verdict.comment)
    print(verdict.comment)
    return 0 if verdict.passed else 1


def _release(args: argparse.Namespace) -> int:
    from .release import release

    build_dataset(_load(args.root, args.agent), args.root / "evals")  # refuses a stale judge
    signer: Signer
    if key := _ed25519(args):
        signer = Ed25519Signer(private_key_path=key[0], kid=key[1])
    else:
        signer = HmacSigner(os.environ[args.sign_key_env])
    headers = {"Authorization": f"Bearer {os.environ['REGISTRY_API_KEY']}"}
    with httpx.Client(base_url=os.environ["REGISTRY_URL"], headers=headers, timeout=60) as client:
        for line in release(
            _load(args.root, args.agent),
            args.result,
            Store(args.store),
            registry=client,
            signer=signer,
            git_commit=args.git_commit,
        ):
            print(line)
    return 0


def _changed(args: argparse.Namespace) -> int:
    """Agents a diff affects, as a JSON list for a CI matrix."""
    changed = changed_agents(args.root, git_changed(args.root, args.base))
    print(json.dumps(sorted(changed)))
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


def _new(args: argparse.Namespace) -> int:
    for path in new_agent(args.root, args.agent, args.template, owner=args.owner,
                          tenant=args.tenant):  # fmt: skip
        print(path)
    print(f"Add to CODEOWNERS: /agents/{args.agent}/ and /evals/{args.agent}/ @{args.owner}")
    return 0


def _source() -> PlatformSource:
    env = os.environ
    return PlatformSource(
        env["PLATFORM_API_URL"],
        env["PLATFORM_API_TOKEN"],
        env["CONTENT_URL"],
        env["CONTENT_TOKEN"],
    )


def _failure_list(args: argparse.Namespace) -> int:
    source = _source()
    for row in source.wrong(args.agent, args.since):
        kind = row.get("error_type") or "-"
        print(f"{row['run_id']} {row['version']} wrong {row['source']} {kind}")
    for run in source.failed(args.agent, args.since):
        code = (run.get("error") or {}).get("code", "-")
        print(f"{run['run_id']} {run['version']} failed {code}")
    return 0


def _failure_draft(args: argparse.Namespace) -> int:
    package = _load(args.root, args.agent)
    draft = draft_case(_source(), package, args.run_id)
    args.patch.write_text(patch(args.root, package, draft), encoding="utf-8")
    print(f"{args.patch}: adds {draft.case['id']} with an empty expected answer.")
    for note in draft.notes:
        print(f"  {note}")
    print(f"On a new branch run `git apply {args.patch}` and, BEFORE you commit, replace the run's")
    print(
        "texts with invented ones (then set 'invented_data' to true), write 'expected_answer' and"
    )
    print("the checks.")
    return 0


def _live(args: argparse.Namespace) -> int:
    package = _load(args.root, args.agent)
    rules = live_rules(package)
    seed = args.seed or secrets.token_hex(8)
    headers = {"Authorization": f"Bearer {os.environ['PLATFORM_API_TOKEN']}"}
    with httpx.Client(base_url=os.environ["PLATFORM_API_URL"], headers=headers) as client:
        runs = finished_runs(client, package.name, args.since)
        total, selected = select(runs, rules, seed=seed, rate=args.rate)
    args.out.write_text("".join(json.dumps(r) + "\n" for r in selected), encoding="utf-8")
    flagged = sum(bool(r["rules"]) for r in selected)
    drawn = [r for r in selected if r["sampled"]]
    both = sum(bool(r["rules"]) for r in drawn)
    print(f"{total} finished runs, {flagged} flagged by rules, {len(drawn)} in the random sample "
          f"({both} of them flagged), seed {seed}")  # fmt: skip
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
    one.add_argument("--sign-ed25519-key", help="private key file (PEM), with --sign-kid")
    one.add_argument("--sign-kid")
    one.add_argument("--workers", type=int, default=4, help="cases run in parallel")
    judge = sub.add_parser("judge", help="LLM judges").add_subparsers(required=True)
    one = judge.add_parser("exam", help="measure a judge on its labelled examples")
    one.set_defaults(func=_exam)
    one.add_argument("judge")
    one.add_argument("--workers", type=int, default=4)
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
    one.add_argument("--sign-ed25519-key", help="private key file (PEM), with --sign-kid")
    one.add_argument("--sign-kid")
    one.add_argument("--git-commit")
    one = command("changed", _changed, "agents affected since a git ref")
    one.add_argument("--base", required=True)
    one = command("drift", _drift, "compare tools/ with what a real MCP server lists")
    one.add_argument("--url", required=True)
    one = command("mock", _mock, "serve the mock tools over MCP")
    one.add_argument("--host", default="127.0.0.1")
    one.add_argument("--port", type=int, default=PORT)
    one = command("new", _new, "a new agent with a working test set, from a template")
    one.add_argument("agent")
    one.add_argument("--template", required=True, choices=TEMPLATES)
    one.add_argument("--owner", required=True, help="owning team")
    one.add_argument("--tenant", required=True)
    failure = sub.add_parser("failure", help="turn a run marked wrong into a test case")
    actions = failure.add_subparsers(required=True)
    one = actions.add_parser("list", help="runs of an agent marked wrong or failed")
    one.set_defaults(func=_failure_list)
    one.add_argument("agent")
    one.add_argument("--since", help="RFC 3339 time")
    one = actions.add_parser("draft", help="write a patch with a case draft")
    one.set_defaults(func=_failure_draft)
    one.add_argument("agent")
    one.add_argument("run_id")
    one.add_argument("--patch", type=Path, required=True)
    one = command("live", _live, "code rules on all live runs, and a random sample")
    one.add_argument("agent")
    one.add_argument("--since", required=True, help="RFC 3339 time")
    one.add_argument("--rate", type=float, default=0.05, help="share of runs in the sample")
    one.add_argument("--seed", help="to draw the same sample again")
    one.add_argument("--out", type=Path, required=True)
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
