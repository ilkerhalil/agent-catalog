from __future__ import annotations

import json
from pathlib import Path

from catalog_kit.cli import main

EXPORT = {
    "name": "sample-agent",
    "prompt": "Write user stories.",
    "skills": [{"name": "story-writing", "content": "Use the template."}],
    "evals": [{"input": "Story for login", "expected": "As a user"}],
}


def test_a_converted_export_validates_and_its_cases_have_ids(catalog: Path, tmp_path: Path) -> None:
    export = tmp_path / "export.json"
    export.write_text(json.dumps(EXPORT))
    args = ["--root", str(catalog), "convert", str(export), "--tenant", "kartlar"]
    assert main(args) == 0
    # A person writes the test of each skill; until then the package is refused.
    assert main(["--root", str(catalog), "validate", "sample-agent"]) == 1
    (catalog / "evals/skills/story-writing.yaml").write_text(
        "phrases: [As a]\nfires: [{input: {text: A story}}]\nsilent: [{input: {text: Hi}}]\n"
    )
    assert main(["--root", str(catalog), "validate", "sample-agent"]) == 0
    assert '"id": "case-001"' in (catalog / "evals/sample-agent/cases.jsonl").read_text()
    assert main(args) == 1  # never overwrites a package


def test_an_unsafe_name_is_refused(catalog: Path, tmp_path: Path) -> None:
    export = tmp_path / "export.json"
    export.write_text(json.dumps(EXPORT | {"name": "../escape"}))
    assert main(["--root", str(catalog), "convert", str(export), "--tenant", "kartlar"]) == 1
