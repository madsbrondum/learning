from datetime import date

import pandas as pd

import fetch_prices as fp


def test_market_index_averages_half_hours_and_drops_no_trade(monkeypatch):
    def row(t, price, volume, provider="APXMIDP"):
        return {"startTime": t, "dataProvider": provider,
                "price": price, "volume": volume}

    monkeypatch.setattr(fp, "_market_index_week", lambda start, end: [
        row("2025-01-01T00:30:00Z", 30, 5),
        row("2025-01-01T00:00:00Z", 10, 5),
        row("2025-01-01T00:00:00Z", 0, 0, "N2EXMIDP"),
        row("2025-01-01T01:00:00Z", 50, 5),
        row("2025-01-01T01:30:00Z", 0, 0),
    ])
    s = fp.market_index(date(2025, 1, 1), date(2025, 1, 1))
    assert s.tolist() == [20, 50]
    assert s.index[0] == pd.Timestamp("2025-01-01", tz="UTC")
