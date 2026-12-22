"""Secret scan for files that end up in a package, a tool definition or a test set."""

from __future__ import annotations

import re
from pathlib import Path

PATTERNS = {
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "API key": re.compile(r"\b(?:sk|ghp|gho|xox[baprs])[-_][A-Za-z0-9_-]{16,}"),
    "JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    "password in URL": re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@"),
    "hard-coded credential": re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|sifre|parola)\b"
        r"[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9+/_!@#%^&*.-]{8,}"
    ),
}


def scan_secrets(path: Path, label: str) -> list[str]:
    """Problems as `<label>:<line>: possible <kind>`. The matched text is never echoed."""
    text = path.read_bytes().decode("utf-8", errors="replace")
    return [
        f"{label}:{number}: possible {kind}"
        for number, line in enumerate(text.splitlines(), start=1)
        for kind, pattern in PATTERNS.items()
        if pattern.search(line)
    ]
