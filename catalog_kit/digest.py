"""package_digest and the package archive, as defined in CONTRACTS.md. Standard library only.

`__pycache__` directories are not part of a package. Timestamps and modes never count.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
from pathlib import Path


def package_files(root: str | Path) -> list[tuple[str, Path]]:
    """(POSIX path relative to the package root, file), sorted by path."""
    base = Path(root)
    if not base.is_dir():
        raise FileNotFoundError(f"package not found: {base}")
    files = []
    for path in base.rglob("*"):
        relative = path.relative_to(base)
        if "__pycache__" in relative.parts:
            continue
        if path.is_symlink():
            raise ValueError(f"symlinks are not allowed in a package: {relative.as_posix()}")
        if path.is_file():
            files.append((relative.as_posix(), path))
    return sorted(files)


def digest_entries(entries: list[tuple[str, bytes]]) -> str:
    lines = "".join(
        f"{name}\0{hashlib.sha256(data).hexdigest()}\n" for name, data in sorted(entries)
    )
    return "sha256:" + hashlib.sha256(lines.encode("utf-8")).hexdigest()


def package_digest(path: str | Path) -> str:
    return digest_entries([(name, file.read_bytes()) for name, file in package_files(path)])


def package_archive(path: str | Path) -> bytes:
    """Reproducible tar.gz: sorted entries, zero mtime/uid/gid, fixed mode."""
    buffer = io.BytesIO()
    with (
        gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive,
    ):
        for name, file in package_files(path):
            data = file.read_bytes()
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()
