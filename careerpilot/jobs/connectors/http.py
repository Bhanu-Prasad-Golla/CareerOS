"""Polite HTTP client used by all connectors.

- identifies itself with a generic User-Agent (no personal data)
- waits between requests to the SAME host (rate limit); different hosts do not block
  each other, so independent sources can run in parallel threads
- timeouts on every request; bounded retries (HTTP 429/5xx, timeouts) that honour
  the server's Retry-After header
- robots.txt is checked for web pages/feeds (documented APIs are meant for programs)
- thread-safe; per-host statistics (requests, retries, 429/5xx, timeouts, latency)
"""

from __future__ import annotations

import email.utils
import hashlib
import json
import os
import socket
import threading
import time
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

USER_AGENT = "CareerPilotAI/0.2 (personal job search assistant; low request rate)"
MIN_ALLOWED_INTERVAL = 0.5       # floor for any configured per-host interval
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_RETRY_AFTER = 60.0           # never sleep longer than this for one retry


def _retry_after(headers) -> float | None:
    value = headers.get("Retry-After") if headers else None
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
            return max(0.0, when.timestamp() - time.time())
        except (TypeError, ValueError):
            return None


class HostStats:
    __slots__ = ("requests", "cache_hits", "retries", "http_429", "http_5xx", "timeouts",
                 "errors", "latency_total", "latency_max", "interval_reverted")

    def __init__(self):
        for name in self.__slots__:
            setattr(self, name, 0)

    def as_dict(self) -> dict:
        d = {n: getattr(self, n) for n in self.__slots__}
        d["latency_avg"] = round(self.latency_total / self.requests, 3) if self.requests else 0.0
        d["latency_total"] = round(self.latency_total, 2)
        d["latency_max"] = round(self.latency_max, 2)
        return d


class HttpClient:
    """cache_dir + cache_ttl: responses are cached on disk (file name = SHA-256 of the
    request, so API keys in URLs are never written in clear text)."""

    def __init__(self, min_interval: float = 1.5, timeout: float = 20.0,
                 cache_dir: Path | None = None, cache_ttl: float = 6 * 3600,
                 max_retries: int = 2, backoff: float = 2.0):
        self.min_interval = min_interval
        self.timeout = timeout
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_ttl = cache_ttl
        self.max_retries = max_retries
        self.backoff = backoff
        self.cache_hits = 0
        self.requests = 0
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}               # host -> time of last reserved slot
        self._host_interval: dict[str, float] = {}      # host -> per-source override
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self.host_stats: dict[str, HostStats] = {}

    # ------------------------------------------------------------ configuration
    def set_host_interval(self, host: str, seconds: float) -> float:
        """Source-specific minimum gap between requests to one host (floor 0.5 s)."""
        seconds = max(float(seconds), MIN_ALLOWED_INTERVAL)
        with self._lock:
            self._host_interval[host] = seconds
        return seconds

    def stats_snapshot(self) -> dict:
        with self._lock:
            return {h: s.as_dict() for h, s in self.host_stats.items()}

    def _stat(self, host: str) -> HostStats:           # caller holds self._lock
        return self.host_stats.setdefault(host, HostStats())

    # ------------------------------------------------------------ cache
    def _cache_file(self, url: str, headers: dict) -> Path | None:
        if not self.cache_dir:
            return None
        key = hashlib.sha256(f"{url}|{sorted(headers.items())}".encode()).hexdigest()
        return self.cache_dir / f"{key}.cache"

    def _read_cache(self, path: Path | None, host: str) -> str | None:
        if path and path.is_file() and time.time() - path.stat().st_mtime < self.cache_ttl:
            try:
                body = path.read_text(encoding="utf-8")
            except OSError:
                return None
            with self._lock:
                self.cache_hits += 1
                self._stat(host).cache_hits += 1
            return body
        return None

    def _write_cache(self, path: Path | None, body: str) -> None:
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, path)       # atomic: a parallel reader never sees half a file

    # ------------------------------------------------------------ rate limit
    def _wait(self, host: str = "") -> None:
        """Reserve the next free slot for this host, then sleep until it starts."""
        with self._lock:
            interval = self._host_interval.get(host, self.min_interval)
            now = time.monotonic()
            slot = max(now, self._last.get(host, 0.0) + interval)
            self._last[host] = slot
        delay = slot - now
        if delay > 0:
            time.sleep(delay)

    # ------------------------------------------------------------ network
    def _open(self, req: urllib.request.Request, host: str) -> str:
        """One logical request: rate-limited, timed, with bounded retries."""
        attempt = 0
        while True:
            self._wait(host)
            started = time.perf_counter()
            wait_more = None
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    charset = resp.headers.get_content_charset() or "utf-8"
                    body = resp.read().decode(charset, errors="replace")
                self._record(host, time.perf_counter() - started)
                return body
            except urllib.error.HTTPError as exc:
                self._record(host, time.perf_counter() - started,
                             status=exc.code)
                if exc.code not in RETRY_STATUS or attempt >= self.max_retries:
                    raise
                wait_more = _retry_after(exc.headers)
            except (TimeoutError, socket.timeout) as exc:
                self._record(host, time.perf_counter() - started, timeout=True)
                if attempt >= self.max_retries:
                    raise
            except urllib.error.URLError as exc:
                timed_out = isinstance(exc.reason, (TimeoutError, socket.timeout))
                self._record(host, time.perf_counter() - started, timeout=timed_out,
                             error=not timed_out)
                if not timed_out or attempt >= self.max_retries:
                    raise           # DNS / connection failures are not retried (fail fast)
            attempt += 1
            with self._lock:
                self._stat(host).retries += 1
            pause = min(MAX_RETRY_AFTER, wait_more if wait_more is not None
                        else self.backoff * 2 ** (attempt - 1))
            time.sleep(pause)

    def _record(self, host: str, seconds: float, status: int | None = None,
                timeout: bool = False, error: bool = False) -> None:
        with self._lock:
            st = self._stat(host)
            self.requests += 1
            st.requests += 1
            st.latency_total += seconds
            st.latency_max = max(st.latency_max, seconds)
            if status == 429:
                st.http_429 += 1
                if self._host_interval.pop(host, None) is not None:
                    st.interval_reverted += 1      # throttled: back to the default interval
            elif status and status >= 500:
                st.http_5xx += 1
            st.timeouts += timeout
            st.errors += error or (status is not None and status != 429 and status < 500)

    def get_text(self, url: str, params: dict | None = None, headers: dict | None = None) -> str:
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
        all_headers = {"User-Agent": USER_AGENT, **(headers or {})}
        host = urllib.parse.urlsplit(url).netloc
        cache_file = self._cache_file(url, all_headers)
        cached = self._read_cache(cache_file, host)
        if cached is not None:
            return cached
        body = self._open(urllib.request.Request(url, headers=all_headers), host)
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
        return json.loads(self._open(req, urllib.parse.urlsplit(url).netloc))

    def robots_allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            parser = self._robots.get(root)
        if parser is None:
            parser = urllib.robotparser.RobotFileParser(root + "/robots.txt")
            try:
                self._wait(parts.netloc)
                parser.read()  # 401/403 => disallow all, 404 => allow all
            except OSError:
                return False   # cannot check => do not fetch
            with self._lock:
                self._robots[root] = parser
        return parser.can_fetch(USER_AGENT, url)
