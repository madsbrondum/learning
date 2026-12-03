"""Unit tests with HTTP mocked out. Run: pytest"""

import json
from datetime import timedelta

import pandas as pd
import pytest

import gbpower as gb
from gbpower import _http, elexon, neso, nordpool, tools


def test_periods_in_day_handles_clock_changes():
    assert _http.periods_in_day("2026-03-29") == 46
    assert _http.periods_in_day("2026-10-25") == 50
    assert _http.periods_in_day("2026-12-01") == 48


def test_time_chunks_respect_max_span():
    chunks = list(_http.time_chunks("2026-12-01", "2026-12-03T12:00Z", timedelta(days=1)))
    assert len(chunks) == 3
    assert chunks[-1][1].isoformat() == "2026-12-03T12:00:00+00:00"
    with pytest.raises(ValueError):
        list(_http.time_chunks("2026-12-02", "2026-12-01", timedelta(days=1)))


def test_imbalance_prices_one_call_per_settlement_date(monkeypatch):
    calls = []

    def fake(url, params=None):
        calls.append(url)
        d = url.rsplit("/", 1)[1]
        return {"data": [{"settlementDate": d, "settlementPeriod": 1, "startTime": f"{d}T00:00:00Z",
                          "systemSellPrice": 80.0, "systemBuyPrice": 80.0, "netImbalanceVolume": 120.0,
                          "createdDateTime": f"{d}T01:00:00Z", "unwanted": 1}]}

    monkeypatch.setattr(elexon, "get_json", fake)
    df = gb.imbalance_prices("2026-12-01", "2026-12-03")
    assert len(calls) == 3
    assert "unwanted" not in df.columns
    assert str(df["startTime"].dt.tz) == "UTC"


def test_market_index_chunks_dedupes_and_excludes_end(monkeypatch):
    seen = []

    def fake(url, params=None):
        seen.append((params["from"], params["to"]))
        # API returns both endpoints inclusive
        return {"data": [
            {"startTime": params["from"].replace("Z", ":00Z"), "dataProvider": "APXMIDP", "price": 100, "volume": 10},
            {"startTime": params["to"].replace("Z", ":00Z"), "dataProvider": "APXMIDP", "price": 100, "volume": 10},
        ]}

    monkeypatch.setattr(elexon, "get_json", fake)
    df = gb.market_index_prices("2026-11-01", "2026-11-15")
    assert len(seen) == 2  # 14 days at max 7 per request
    assert df["startTime"].is_unique
    assert df["startTime"].max() < pd.Timestamp("2026-11-15", tz="UTC")


def test_vwap_weights_by_volume_and_skips_zero():
    mid = pd.DataFrame({
        "startTime": pd.to_datetime(["2026-12-01T00:00Z", "2026-12-01T00:30Z", "2026-12-01T01:00Z"], utc=True),
        "price": [100.0, 200.0, 999.0],
        "volume": [1.0, 3.0, 0.0],
    })
    out = gb.vwap(mid)
    assert out["vwap"].iloc[0] == pytest.approx(175.0)
    assert out["volume"].iloc[0] == 4.0


def test_day_ahead_parses_and_skips_unpublished(monkeypatch):
    def fake(url, params=None):
        if params["date"] == "2026-12-02":
            return None  # 204
        return {"multiAreaEntries": [{"deliveryStart": "2026-11-30T23:00:00Z",
                                      "deliveryEnd": "2026-12-01T00:00:00Z", "entryPerArea": {"UK": 148.2}}]}

    monkeypatch.setattr(nordpool, "get_json", fake)
    df = gb.day_ahead_prices("2026-12-01", "2026-12-02")
    assert len(df) == 1 and df["price"].iloc[0] == 148.2


def test_ancillary_query_uses_utc_bounds_for_uk_days(monkeypatch):
    captured = {}

    def fake(url, params=None):
        captured["sql"] = params["sql"]
        return {"success": True, "result": {"records": [
            {"_id": 1, "_full_text": "x", "auctionProduct": "DCH", "deliveryStart": "2026-06-30T23:00:00",
             "deliveryEnd": "2026-07-01T03:00:00", "clearingPrice": "1.5", "clearedVolume": "100"}]}}

    monkeypatch.setattr(neso, "get_json", fake)
    df = gb.ancillary_auction_results("2026-07-01", "2026-07-01", products=["DCH"])
    assert "'2026-06-30T23:00:00'" in captured["sql"] and "'2026-07-01T23:00:00'" in captured["sql"]
    assert "'DCH'" in captured["sql"]
    assert df["clearingPrice"].dtype.kind == "f"
    assert "_full_text" not in df.columns
    assert str(df["deliveryStart"].dt.tz) == "UTC"


def test_ancillary_quotes_are_escaped(monkeypatch):
    captured = {}
    monkeypatch.setattr(neso, "get_json", lambda url, params=None: captured.update(params) or
                        {"success": True, "result": {"records": []}})
    gb.ancillary_auction_results("2026-07-01", "2026-07-01", products=["x' OR '1'='1"])
    assert "'x'' OR ''1''=''1'" in captured["sql"]


def test_capacity_market_filters(monkeypatch):
    recs = [
        {"Auction Name": "2027-28 (T-4) Four Year Ahead Capacity Auction", "Clearing Price_GBP per kW per year": 63,
         "Auction Target Capacity_MW": 1, "Total Volume of Agreements Awarded": 1, "Base Period for the Agreement": "x"},
        {"Auction Name": "2024-25 (T-1) One Year Ahead Capacity Auction", "Clearing Price_GBP per kW per year": 35.79,
         "Auction Target Capacity_MW": 1, "Total Volume of Agreements Awarded": 1, "Base Period for the Agreement": "x"},
        {"Auction Name": "2030-31 (T-4) Four Year Ahead Capacity Auction", "Clearing Price_GBP per kW per year": None,
         "Auction Target Capacity_MW": None, "Total Volume of Agreements Awarded": None, "Base Period for the Agreement": None},
    ]
    monkeypatch.setattr(neso, "get_json", lambda url, params=None: {"result": {"records": recs}})
    assert list(gb.capacity_market_clearing_prices("T-4")["deliveryYear"]) == ["2027-28"]
    assert len(gb.capacity_market_clearing_prices("all", include_pending=True)) == 3


def test_tool_specs_are_wellformed():
    names = [t["name"] for t in gb.TOOLS]
    assert len(names) == len(set(names))
    for t in gb.TOOLS:
        assert t["input_schema"]["type"] == "object"
        assert set(t["input_schema"]["required"]) <= set(t["input_schema"]["properties"])


def test_call_tool_truncates_and_reports_errors(monkeypatch):
    df = pd.DataFrame({"t": pd.date_range("2026-01-01", periods=10, freq="h", tz="UTC"), "p": range(10)})
    monkeypatch.setitem(tools._REGISTRY, "fake", ({}, lambda: df))
    out = json.loads(gb.call_tool("fake", {}, max_rows=3))
    assert out["row_count"] == 10 and len(out["rows"]) == 3 and "truncated" in out
    assert out["columns"] == ["t", "p"] and out["rows"][0] == ["2026-01-01T00:00Z", 0]
    assert out["summary"]["p"]["max"] == 9
    assert "error" in json.loads(gb.call_tool("nope"))
