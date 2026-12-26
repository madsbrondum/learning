from datetime import date

import pandas as pd
import pytest

import fetch_weather as fw


class Response:
    def __init__(self, status, body):
        self.status_code, self.body, self.text = status, body, str(body)
        self.ok = status < 400

    def json(self):
        return self.body


def fake_api(calls, value=lambda site: float(site)):
    def get(url, params, timeout):
        calls.append((url, params))
        start = params.get("start_date", "2025-01-01")
        times = pd.date_range(start, f"{params.get('end_date', start)} 23:00", freq="h")
        return Response(200, [
            {"hourly": {"time": [f"{t:%Y-%m-%dT%H:%M}" for t in times],
                        params["hourly"]: [value(i)] * len(times)}}
            for i in range(len(params["latitude"].split(",")))
        ])
    return get


def test_previous_is_leak_safe_and_covers_range_once(monkeypatch):
    calls = []
    monkeypatch.setattr(fw.requests, "get", fake_api(calls))
    df = fw.fetch("previous", date(2025, 1, 1), date(2025, 7, 1))
    assert {p["hourly"] for _, p in calls} == {f"{v}_previous_day2" for v in fw.SITES}
    assert df.index.equals(
        pd.date_range("2025-01-01", "2025-07-01 23:00", freq="h", tz="UTC")
    )
    # Values stay attached to the right site.
    assert df["wind_speed_100m_hornsea"].eq(0).all()
    assert df["wind_speed_100m_whitelee"].eq(6).all()


def test_all_null_columns_are_an_error(monkeypatch):
    monkeypatch.setattr(fw.requests, "get", fake_api([], value=lambda site: None))
    with pytest.raises(fw.WeatherError, match="no data at all"):
        fw.fetch("era5", date(2025, 1, 1), date(2025, 1, 1))


def test_daily_limit_fails_without_retrying(monkeypatch):
    calls = []

    def get(*a, **k):
        calls.append(1)
        return Response(429, {"reason": "Daily API request limit exceeded."})

    monkeypatch.setattr(fw.requests, "get", get)
    with pytest.raises(fw.WeatherError, match="Daily API"):
        fw.get_json("https://example.com", {})
    assert len(calls) == 1


def test_minutely_limit_waits_and_retries(monkeypatch):
    replies = [Response(429, {"reason": "Minutely API request limit exceeded."}),
               Response(200, {"fine": True})]
    waits = []
    monkeypatch.setattr(fw.requests, "get", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(fw.time, "sleep", waits.append)
    assert fw.get_json("https://example.com", {}) == {"fine": True}
    assert waits == [61]
