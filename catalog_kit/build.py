"""`catalog build`: docket manifest, immutable archive, and the version immutability check."""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

from .digest import digest_entries, listed_skills, package_archive
from .manifest import docket_manifest
from .package import Package
from .store import Store
from .tools import CatalogError


def _version_key(package: Package) -> str:
    spec = package.spec
    return f"versions/{spec['tenant']}/{spec['agent']}/{spec['version']}"


def _immutable(package: Package, other: str, where: str) -> None:
    if other != package.digest:
        raise CatalogError(
            [
                f"{package.name}: version {package.spec['version']} already exists {where} with "
                f"different content ({other[:19]}… != {package.digest[:19]}…); raise the version"
            ]
        )


def check_store(package: Package, store: Store) -> None:
    published = store.get(_version_key(package))
    if published is not None:
        _immutable(package, published.decode().strip(), "in the package store")


def _git(cwd: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True)
    if done.returncode:
        raise CatalogError([f"git {args[0]}: {done.stderr.decode().strip()}"])
    return done.stdout


def _entries_on(repo: Path, ref: str, folder: str) -> list[tuple[str, bytes]]:
    # ls-tree also verifies the ref, so a typo fails instead of looking like a new agent.
    listing = _git(repo, "ls-tree", "-r", "-z", "--name-only", ref, "--", folder).decode()
    return [
        (name.removeprefix(folder + "/"), _git(repo, "cat-file", "blob", f"{ref}:{name}"))
        for name in listing.split("\0")
        if name and "__pycache__" not in name
    ]


def check_base(package: Package, ref: str) -> None:
    """Compare with the same package on a git ref (the PR's base branch)."""
    root = package.path.resolve()
    repo = Path(_git(root, "rev-parse", "--show-toplevel").decode().strip())
    folder = root.relative_to(repo).as_posix()
    entries = _entries_on(repo, ref, folder)
    if not entries:
        return
    spec = yaml.safe_load(dict(entries).get("agent.yaml", b"{}")) or {}
    catalog = root.parents[1].relative_to(repo).as_posix()
    for skill in listed_skills(spec):
        if not any(name.startswith(f"skills/{skill}/") for name, _ in entries):
            shared = _entries_on(repo, ref, Path(catalog, "skills", skill).as_posix())
            entries += [(f"skills/{skill}/{name}", data) for name, data in shared]
    if spec.get("version") == package.spec["version"]:
        _immutable(package, digest_entries(entries), f"on {ref}")


def build(package: Package, out: Path) -> tuple[Path, Path]:
    """Write <out>/<agent>-<version>.manifest.json and <out>/packages/<hex>.tar.gz."""
    archive = out / "packages" / f"{package.digest.removeprefix('sha256:')}.tar.gz"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(package_archive(package.path))
    manifest = out / f"{package.name}-{package.spec['version']}.manifest.json"
    body = docket_manifest(package).model_dump_json(indent=2, exclude_none=True)
    manifest.write_text(body + "\n", encoding="utf-8")
    return manifest, archive


def publish(package: Package, store: Store) -> str:
    """Put the archive under its digest and record the version. Never overwrites a version."""
    check_store(package, store)
    key = f"packages/{package.digest.removeprefix('sha256:')}.tar.gz"
    store.put(key, package_archive(package.path))
    store.put(_version_key(package), package.digest.encode())
    return key


def git_changed(root: Path, ref: str) -> list[str]:
    """Paths under `root` that differ between `ref` and HEAD."""
    out = _git(root, "diff", "--name-only", "--relative", "-z", f"{ref}...HEAD")
    return [path for path in out.decode().split("\0") if path]
