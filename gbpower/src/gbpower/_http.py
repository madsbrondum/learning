"""Shared HTTP session, date handling and range chunking."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterator

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_TIMEOUT = 30
LONDON = "Europe/London"

DateLike = str | date | datetime

_session: requests.Session | None = None


def session() -> requests.Session:
    """One shared session with retries on transient errors and rate limits."""
    global _session
    if _session is None:
        s = requests.Session()
        retry = Retry(
            total=4,
            backoff_factor=1.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
        )
        s.mount("https://", HTTPAdapter(max_retries=retry))
        s.headers["User-Agent"] = "gbpower/0.1 (python-requests)"
        s.headers["Accept"] = "application/json"
        _session = s
    return _session


def get_json(url: str, params: dict[str, Any] | None = None) -> Any:
    resp = session().get(url, params=params, timeout=DEFAULT_TIMEOUT)
    if resp.status_code == 204:  # e.g. Nord Pool when there is no data
        return None
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} from {resp.url}: {resp.text[:500]}", response=resp
        )
    return resp.json()


def to_date(d: DateLike) -> date:
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return date.fromisoformat(d[:10])


def to_utc(d: DateLike) -> datetime:
    """Parse to an aware UTC datetime. Naive values and bare dates are taken as UTC."""
    if isinstance(d, datetime):
        dt = d
    elif isinstance(d, date):
        dt = datetime(d.year, d.month, d.day)
    else:
        dt = datetime.fromisoformat(d.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def date_range(start: DateLike, end: DateLike) -> Iterator[date]:
    """Inclusive range of calendar dates."""
    d, last = to_date(start), to_date(end)
    if last < d:
        raise ValueError(f"end {last} is before start {d}")
    while d <= last:
        yield d
        d += timedelta(days=1)


def time_chunks(
    start: DateLike, end: DateLike, max_span: timedelta
) -> Iterator[tuple[datetime, datetime]]:
    """Split [start, end) into windows no longer than max_span."""
    a, b = to_utc(start), to_utc(end)
    if b <= a:
        raise ValueError(f"end {b} must be after start {a}")
    while a < b:
        nxt = min(a + max_span, b)
        yield a, nxt
        a = nxt


def periods_in_day(d: DateLike) -> int:
    """Number of half-hourly settlement periods in a GB settlement day (46/48/50)."""
    from zoneinfo import ZoneInfo

    day = to_date(d)
    tz = ZoneInfo(LONDON)
    a = datetime(day.year, day.month, day.day, tzinfo=tz)
    nxt = day + timedelta(days=1)
    b = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
    span = b.astimezone(timezone.utc) - a.astimezone(timezone.utc)
    return int(span.total_seconds() // 1800)
