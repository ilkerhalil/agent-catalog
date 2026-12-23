"""`catalog new`: a new agent with a working test set."""

from __future__ import annotations

import re
from pathlib import Path

from ..tools import CatalogError

TEMPLATES = ("md", "code", "write")
NAME = re.compile(r"[a-z][a-z0-9-]{1,55}")


def new_agent(root: Path, name: str, template: str, *, owner: str, tenant: str) -> list[Path]:
    """Write agents/<name>/, evals/<name>/ and the test of its skill. Never overwrites."""
    if not NAME.fullmatch(name) or not NAME.fullmatch(tenant) or not NAME.fullmatch(owner):
        raise CatalogError(["agent, owner and tenant: lower case letters, digits and '-'"])
    skill = f"{name}-basics"
    source = Path(__file__).parent / template
    files = {}
    for path in sorted(p for p in source.rglob("*") if p.is_file() and p.suffix != ".pyc"):
        parts = path.relative_to(source).parts
        if parts[0] == "agent":
            target = root.joinpath("agents", name, *parts[1:])
        elif parts[0] == "evals":
            target = root.joinpath("evals", name, *parts[1:])
        else:
            target = root / "evals" / "skills" / f"{skill}.yaml"
        target = Path(str(target).replace("__SKILL__", skill).removesuffix(".tmpl"))
        text = path.read_text(encoding="utf-8")
        for mark, value in (("NAME", name), ("SKILL", skill), ("OWNER", owner), ("TENANT", tenant)):
            text = text.replace(f"__{mark}__", value)
        files[target] = text
    taken = [root / "agents" / name, root / "evals" / name]
    if existing := [str(p) for p in [*taken, *files] if p.exists()]:
        raise CatalogError([f"already exists: {p}" for p in existing])
    for target, text in files.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return list(files)
