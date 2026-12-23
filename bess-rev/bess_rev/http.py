"""HTTP GET with an on-disk cache keyed by URL, retries and polite pacing."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import requests

UTC = timezone.utc
RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpError(RuntimeError):
    pass


def full_url(url: str, params: dict | None = None) -> str:
    if not params:
        return url
    return url + "?" + urlencode(sorted(params.items()))


class Client:
    """Sequential JSON GET client.

    Every response is stored under `cache_dir` as <sha256(url)>.json, with the URL and
    fetch time next to the raw body. A cached entry is reused unless:
      * `refresh` is set, or
      * the request covered time that had not happened yet when it was fetched
        (`incomplete_until` is later than the fetch time) and the entry is older than
        `stale_hours`. That stops a part-month run from freezing forever.
    `offline` always uses the cache and fails if an entry is missing.
    """

    def __init__(
        self,
        cache_dir: str | Path = ".bess_rev_cache",
        refresh: bool = False,
        offline: bool = False,
        sleep: float = 0.25,
        stale_hours: float = 6.0,
        max_retries: int = 5,
        timeout: float = 120.0,
        session: requests.Session | None = None,
    ):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.refresh = refresh
        self.offline = offline
        self.sleep = sleep
        self.stale_hours = stale_hours
        self.max_retries = max_retries
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "bess-rev/0.1")
        self.log: list[dict] = []  # one entry per request: url, fetched_at, from_cache

    def _path(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".json")

    def _usable(self, entry: dict, incomplete_until: datetime | None) -> bool:
        if self.offline:
            return True
        if self.refresh:
            return False
        if incomplete_until is None:
            return True
        fetched = datetime.fromisoformat(entry["fetched_at"])
        if fetched >= incomplete_until:
            return True
        return datetime.now(UTC) - fetched < timedelta(hours=self.stale_hours)

    def get_json(self, url: str, params: dict | None = None, incomplete_until: datetime | None = None):
        url = full_url(url, params)
        path = self._path(url)
        if path.exists():
            entry = json.loads(path.read_text())
            if self._usable(entry, incomplete_until):
                self.log.append({"url": url, "fetched_at": entry["fetched_at"], "from_cache": True})
                return json.loads(entry["body"])
        if self.offline:
            raise HttpError(f"offline and not cached: {url}")
        body = self._fetch(url)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as e:
            raise HttpError(f"non-JSON response from {url}: {body[:200]!r}") from e
        entry = {"url": url, "fetched_at": datetime.now(UTC).isoformat(), "body": body}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry))
        tmp.replace(path)
        self.log.append({"url": url, "fetched_at": entry["fetched_at"], "from_cache": False})
        return data

    def _fetch(self, url: str) -> str:
        delay = 1.0
        last = ""
        for attempt in range(self.max_retries + 1):
            try:
                r = self.session.get(url, timeout=self.timeout)
            except requests.RequestException as e:
                last = repr(e)
            else:
                if r.status_code == 200:
                    time.sleep(self.sleep)
                    return r.text
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code not in RETRY_STATUS:
                    raise HttpError(f"{url} -> {last}")
                retry_after = r.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    delay = max(delay, float(retry_after))
            if attempt < self.max_retries:
                time.sleep(delay)
                delay = min(delay * 2, 60.0)
        raise HttpError(f"{url} failed after {self.max_retries + 1} attempts: {last}")
