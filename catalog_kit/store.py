"""The package store: a directory, or an HTTP server that accepts GET and PUT.

Keys: packages/<hex>.tar.gz, versions/<tenant>/<agent>/<version>, baselines/<tenant>/<agent>/*.
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx


class Store:
    def __init__(self, location: str) -> None:
        self.location = location.rstrip("/")
        self.remote = location.startswith(("http://", "https://"))

    def _request(self, method: str, key: str, data: bytes | None = None) -> httpx.Response:
        token = os.environ.get("PACKAGE_STORE_TOKEN")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        url = f"{self.location}/{key}"
        return httpx.request(method, url, content=data, headers=headers, timeout=30)

    def get(self, key: str) -> bytes | None:
        if not self.remote:
            path = Path(self.location) / key
            return path.read_bytes() if path.is_file() else None
        response = self._request("GET", key)
        if response.status_code == 404:
            return None
        return response.raise_for_status().content

    def put(self, key: str, data: bytes) -> None:
        if self.remote:
            self._request("PUT", key, data).raise_for_status()
            return
        path = Path(self.location) / key
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}")
        temporary.write_bytes(data)
        temporary.replace(path)
