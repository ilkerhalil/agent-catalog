from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import ROOT, edit

from catalog_kit.build import publish
from catalog_kit.cli import main
from catalog_kit.digest import package_archive
from catalog_kit.package import load_package, package_digest
from catalog_kit.store import Store
from catalog_kit.tools import CatalogError, load_tools

AGENT = ROOT / "agents/claim-triage"


def test_digest_follows_the_contract() -> None:
    lines = ""
    for path in sorted(p.relative_to(AGENT).as_posix() for p in AGENT.rglob("*") if p.is_file()):
        lines += f"{path}\0{hashlib.sha256((AGENT / path).read_bytes()).hexdigest()}\n"
    assert package_digest(AGENT) == "sha256:" + hashlib.sha256(lines.encode()).hexdigest()


def test_one_letter_changes_the_digest_but_times_and_modes_do_not(tmp_path: Path) -> None:
    copy = tmp_path / "claim-triage"
    shutil.copytree(AGENT, copy)
    for path in copy.rglob("*"):
        os.utime(path, (1, 1))
        if path.is_file():
            path.chmod(0o600)
    (copy / "__pycache__").mkdir()
    (copy / "__pycache__/agent.pyc").write_bytes(b"x")
    assert package_digest(copy) == package_digest(AGENT)
    assert package_archive(copy) == package_archive(AGENT)
    edit(copy / "prompt.md", "kısa", "kisa")
    assert package_digest(copy) != package_digest(AGENT)


def test_build_writes_manifest_and_archive_that_unpacks_to_the_same_digest(tmp_path: Path) -> None:
    import tarfile

    assert main(["--root", str(ROOT), "build", "claim-triage", "--out", str(tmp_path)]) == 0
    archive = tmp_path / "packages" / f"{package_digest(AGENT)[7:]}.tar.gz"
    assert (tmp_path / "claim-triage-1.1.0.manifest.json").is_file()
    with tarfile.open(archive) as tar:
        assert {(m.mtime, m.uid, m.gid, m.mode) for m in tar} == {(0, 0, 0, 0o644)}
        tar.extractall(tmp_path / "unpacked", filter="data")
    assert package_digest(tmp_path / "unpacked") == package_digest(AGENT)


@pytest.mark.skipif(not shutil.which("docker"), reason="docker is not installed")
def test_two_different_machines_get_the_same_digest_and_archive() -> None:
    script = (
        "import sys, hashlib; sys.path.insert(0, '/src');"
        "from catalog_kit.digest import package_archive, package_digest;"
        "p = '/src/agents/claim-triage';"
        "print(package_digest(p), hashlib.sha256(package_archive(p)).hexdigest())"
    )
    outputs = []
    for image, user in (("python:3.12-slim", "0"), ("python:3.13-alpine", "1234")):
        command = ["docker", "run", "--rm", "--name", f"agent-catalog-digest-{user}",
                   "--memory", "256m", "--network", "none", "--user", user,
                   "-e", "TZ=Asia/Tokyo", "-e", "PYTHONDONTWRITEBYTECODE=1",
                   "-v", f"{ROOT}:/src:ro", image, "python", "-c", script]  # fmt: skip
        outputs.append(subprocess.run(command, check=True, capture_output=True, text=True).stdout)
    digest, archive_hash = outputs[0].split()
    assert outputs[0] == outputs[1]
    assert digest == package_digest(AGENT)
    assert archive_hash == hashlib.sha256(package_archive(AGENT)).hexdigest()


def _load(catalog: Path):
    return load_package(catalog / "agents/claim-triage", load_tools(catalog / "tools"))


def test_same_version_with_other_content_fails_against_the_store(
    catalog: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = str(tmp_path / "store")
    key = publish(_load(catalog), Store(store))
    assert Store(store).get(key) == package_archive(catalog / "agents/claim-triage")
    args = ["--root", str(catalog), "build", "claim-triage", "--out", str(tmp_path / "out")]
    assert main([*args, "--store", store]) == 0
    edit(catalog / "agents/claim-triage/prompt.md", "kısa", "uzun")
    assert main([*args, "--store", store]) == 1
    assert "version 1.1.0 already exists in the package store" in capsys.readouterr().err
    with pytest.raises(CatalogError, match="raise the version"):
        publish(_load(catalog), Store(store))
    edit(catalog / "agents/claim-triage/agent.yaml", "version: 1.1.0", "version: 1.2.0")
    assert main([*args, "--store", store]) == 0


def test_same_version_with_other_content_fails_against_the_base_branch(
    catalog: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "-C", str(catalog), *identity, *args], check=True)

    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-qm", "base")
    args = ["--root", str(catalog), "build", "claim-triage", "--out", str(tmp_path / "out")]
    assert main([*args, "--base", "main"]) == 0
    edit(catalog / "agents/claim-triage/prompt.md", "kısa", "uzun")
    assert main([*args, "--base", "main"]) == 1
    assert "already exists on main" in capsys.readouterr().err
    assert main([*args, "--base", "no-such-ref"]) == 1
    edit(catalog / "agents/claim-triage/agent.yaml", "version: 1.1.0", "version: 1.2.0")
    assert main([*args, "--base", "main"]) == 0

    git("add", ".")
    git("commit", "-qm", "change")
    capsys.readouterr()
    assert main(["--root", str(catalog), "changed", "--base", "HEAD~1"]) == 0
    assert capsys.readouterr().out.strip() == '["claim-triage"]'


def test_http_store(catalog: Path) -> None:
    objects: dict[str, bytes] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = objects.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def do_PUT(self) -> None:
            objects[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        store = Store(f"http://127.0.0.1:{server.server_port}")
        package = _load(catalog)
        key = publish(package, store)
        assert objects[f"/{key}"] == package_archive(package.path)
        assert store.get("packages/none") is None
    finally:
        server.shutdown()
