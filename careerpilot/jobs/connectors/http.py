"""Polite HTTP client used by all connectors.

- identifies itself with a generic User-Agent (no personal data)
- waits between requests (rate limit)
- timeouts on every request
- robots.txt is checked for web pages/feeds (documented APIs are meant for programs)
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
import urllib.parse
import urllib.request
import urllib.robotparser

USER_AGENT = "CareerPilotAI/0.2 (personal job search assistant; low request rate)"


class HttpClient:
    """cache_dir + cache_ttl: responses are cached on disk (file name = SHA-256 of the
    request, so API keys in URLs are never written in clear text)."""

    def __init__(self, min_interval: float = 1.5, timeout: float = 20.0,
                 cache_dir: Path | None = None, cache_ttl: float = 6 * 3600):
        self.min_interval = min_interval
        self.timeout = timeout
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_ttl = cache_ttl
        self.cache_hits = 0
        self.requests = 0
        self._last = 0.0
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}

    def _cache_file(self, url: str, headers: dict) -> Path | None:
        if not self.cache_dir:
            return None
        key = hashlib.sha256(f"{url}|{sorted(headers.items())}".encode()).hexdigest()
        return self.cache_dir / f"{key}.cache"

    def _read_cache(self, path: Path | None) -> str | None:
        if path and path.is_file() and time.time() - path.stat().st_mtime < self.cache_ttl:
            self.cache_hits += 1
            return path.read_text(encoding="utf-8")
        return None

    def _write_cache(self, path: Path | None, body: str) -> None:
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")

    def _wait(self) -> None:
        delay = self.min_interval - (time.monotonic() - self._last)
        if delay > 0:
            time.sleep(delay)
        self._last = time.monotonic()

    def get_text(self, url: str, params: dict | None = None, headers: dict | None = None) -> str:
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
        all_headers = {"User-Agent": USER_AGENT, **(headers or {})}
        cache_file = self._cache_file(url, all_headers)
        cached = self._read_cache(cache_file)
        if cached is not None:
            return cached
        req = urllib.request.Request(url, headers=all_headers)
        self._wait()
        self.requests += 1
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            body = resp.read().decode(charset, errors="replace")
        self._write_cache(cache_file, body)
        return body

    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None):
        return json.loads(self.get_text(url, params, {"Accept": "application/json",
                                                      **(headers or {})}))

    def post_json(self, url: str, body: dict, headers: dict | None = None):
        """POST a JSON body (public search endpoints such as Workday career sites); not cached."""
        data = json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, headers={
            "User-Agent": USER_AGENT, "Content-Type": "application/json",
            "Accept": "application/json", **(headers or {})})
        self._wait()
        self.requests += 1
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            return json.loads(resp.read().decode(charset, errors="replace"))

    def robots_allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        parser = self._robots.get(root)
        if parser is None:
            parser = urllib.robotparser.RobotFileParser(root + "/robots.txt")
            try:
                self._wait()
                parser.read()  # 401/403 => disallow all, 404 => allow all
            except OSError:
                return False   # cannot check => do not fetch
            self._robots[root] = parser
        return parser.can_fetch(USER_AGENT, url)
