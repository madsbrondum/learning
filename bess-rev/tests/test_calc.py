from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from bess_rev import calc

UTC = timezone.utc


def ts(s):
    return pd.Timestamp(s, tz="UTC")


# --- trapezoid integration of PN segments -------------------------------------------------

def test_flat_segment():
    assert calc.segment_mwh(10, 10, 0.5) == pytest.approx(5.0)


def test_ramp_segment_is_trapezoid():
    # 5-minute ramp from -4 MW to -2 MW: mean -3 MW for 1/12 h
    assert calc.segment_mwh(-4, -2, 5 / 60) == pytest.approx(-0.25)


def test_ramp_through_zero_splits_export_and_import():
    exp, imp = calc.segment_split_mwh(-2, 2, 1.0)
    assert exp == pytest.approx(0.5)
    assert imp == pytest.approx(0.5)
    exp, imp = calc.segment_split_mwh(6, -2, 1.0)  # crosses at 3/4 of the hour
    assert exp == pytest.approx(6 / 2 * 0.75)
    assert imp == pytest.approx(2 / 2 * 0.25)
    assert exp - imp == pytest.approx(calc.segment_mwh(6, -2, 1.0))


def test_pn_energy_by_period_sums_five_minute_segments():
    t0 = ts("2026-12-01T23:30:00")
    rows = []
    for i in range(6):  # period 48: 5 flat segments at -4 MW, then a ramp -4 -> -2
        a = t0 + pd.Timedelta(minutes=5 * i)
        rows.append(("2026-12-01", 48, a, a + pd.Timedelta(minutes=5), -4, -2 if i == 5 else -4))
    a = ts("2026-12-02T00:00:00")  # period 1 next day: ramp -2 -> 0, then export at 10 MW for 25 min
    rows.append(("2026-12-02", 1, a, a + pd.Timedelta(minutes=5), -2, 0))
    rows.append(("2026-12-02", 1, a + pd.Timedelta(minutes=5), a + pd.Timedelta(minutes=30), 10, 10))
    rows.append(rows[0])  # duplicate from a chunk boundary must not double count
    df = pd.DataFrame(rows, columns=["settlementDate", "settlementPeriod", "timeFrom", "timeTo", "levelFrom", "levelTo"])
    out = calc.pn_energy_by_period(df[::-1])  # Elexon returns newest first
    assert list(out["settlementPeriod"]) == [48, 1]
    assert out.loc[0, "net_mwh"] == pytest.approx(-(5 * 4 + 3) / 12)
    assert out.loc[1, "import_mwh"] == pytest.approx(1 / 12)
    assert out.loc[1, "export_mwh"] == pytest.approx(10 * 25 / 60)
    assert out.loc[1, "start"] == a


def test_pn_energy_empty():
    assert calc.pn_energy_by_period(pd.DataFrame()).empty


# --- 7-day chunking -------------------------------------------------------------------------

def test_chunks_cover_range_without_gaps_and_respect_limit():
    w = calc.month_window("2026-12")
    chunks = calc.chunk_ranges(w.start, w.end, 6)
    assert chunks[0][0] == w.start and chunks[-1][1] == w.end
    assert all(b == chunks[i + 1][0] for i, (_, b) in enumerate(chunks[:-1]))
    assert all(b - a <= timedelta(days=6) for a, b in chunks)
    assert len(chunks) == 6  # 31 days -> 5 x 6 days + 1 day


def test_chunks_short_and_empty_ranges():
    a = datetime(2026, 12, 1, tzinfo=UTC)
    assert calc.chunk_ranges(a, a + timedelta(days=2)) == [(a, a + timedelta(days=2))]
    assert calc.chunk_ranges(a, a) == []
    with pytest.raises(ValueError):
        calc.chunk_ranges(a, a + timedelta(days=1), 0)


# --- windows --------------------------------------------------------------------------------

def test_winter_month_window_is_utc_midnight_and_efa_starts_2300():
    w = calc.month_window("2026-12")
    assert w.start == datetime(2026, 12, 1, tzinfo=UTC)
    assert w.end == datetime(2027, 1, 1, tzinfo=UTC)
    assert w.efa_start == datetime(2026, 11, 30, 23, tzinfo=UTC)
    assert w.days == 31
    assert len(w.settlement_dates) == 31


def test_summer_window_follows_uk_clock():
    w = calc.month_window("2026-07")
    assert w.start == datetime(2026, 6, 30, 23, tzinfo=UTC)
    assert w.efa_start == datetime(2026, 6, 30, 22, tzinfo=UTC)  # 23:00 BST


def test_clock_change_months_have_odd_lengths():
    assert calc.month_window("2026-03").days == pytest.approx(31 - 1 / 24)
    assert calc.month_window("2026-10").days == pytest.approx(31 + 1 / 24)


def test_until_truncates_window():
    w = calc.month_window("2026-12", date(2026, 12, 24))
    assert w.days == 24
    assert w.efa_end == datetime(2026, 12, 24, 23, tzinfo=UTC)
    with pytest.raises(ValueError):
        calc.month_window("2026-12", date(2026, 11, 30))


# --- EFA block revenue ----------------------------------------------------------------------

def _rows(recs):
    df = pd.DataFrame(recs, columns=["auctionProduct", "executedQuantity", "clearingPrice", "deliveryStart", "deliveryEnd"])
    df["deliveryStart"] = pd.to_datetime(df["deliveryStart"], utc=True)
    df["deliveryEnd"] = pd.to_datetime(df["deliveryEnd"], utc=True)
    return df


def test_efa_block_revenue():
    df = calc.auction_revenue(_rows([
        ("DRL", 18.0, 18.23, "2026-12-01T23:00", "2026-12-02T03:00"),   # 4 h block
        ("DRH", 15.0, -1.00, "2026-12-23T23:00", "2026-12-24T03:00"),   # negative price
        ("DCH", 10.0, 2.00, "2026-10-24T22:00", "2026-10-25T03:00"),    # 5 h block, clock change
        ("PQR", 20.0, 3.00, "2026-12-02T10:00", "2026-12-02T10:30"),    # 30 min reserve row
    ]))
    assert list(df["hours"]) == [4, 4, 5, 0.5]
    assert list(df["revenue"]) == pytest.approx([18 * 18.23 * 4, -60.0, 100.0, 30.0])


def test_acceptance_figures_reproduce_spec_total():
    # SUM(qty x price) per product from the manual run of 2026-12-23, all 4 h blocks
    sums = {"DCH": 789.04, "DCL": 219.00, "DML": 5179.88, "DRH": -15.00, "DRL": 37251.50}
    total = sum(sums.values()) * 4
    assert total == pytest.approx(173697.68)
    assert calc.annualise(total, 25, 24) == pytest.approx(105666.1, abs=0.1)


def test_efa_date_label():
    s = pd.Series(pd.to_datetime(["2026-11-30T23:00", "2026-12-01T19:00", "2026-06-30T22:00"], utc=True))
    assert [str(d) for d in calc.efa_date(s)] == ["2026-12-01", "2026-12-01", "2026-07-01"]


# --- annualisation --------------------------------------------------------------------------

def test_annualise():
    assert calc.annualise(1000.0, 10, 365) == pytest.approx(100.0)
    assert calc.annualise(1000.0, 10, 36.5) == pytest.approx(1000.0)
    assert calc.annualise(-500.0, 5, 73) == pytest.approx(-500.0)


def test_annualise_without_coverage_is_none_not_zero():
    assert calc.annualise(1000.0, 10, 0) is None
    with pytest.raises(ValueError):
        calc.annualise(1.0, 0, 10)


# --- response energy models -----------------------------------------------------------------

def test_utilisation_energy_signs():
    rows = _rows([
        ("DRL", 20.0, 1.0, "2026-12-01T23:00", "2026-12-02T03:00"),
        ("DRH", 10.0, 1.0, "2026-12-01T23:00", "2026-12-02T03:00"),
    ])
    c = calc.contracted_mw_by_half_hour(rows)
    assert len(c) == 16
    e = calc.response_energy_from_utilisation(c, {"DRL": 0.10, "DRH": 0.10})
    assert len(e) == 8
    assert e.iloc[0] == pytest.approx(20 * 0.1 * 0.5 - 10 * 0.1 * 0.5)


def test_energy_balance_spills_only_beyond_capacity():
    p = pd.DataFrame({"start": pd.date_range("2026-12-01", periods=4, freq="30min", tz="UTC"),
                      "export_mwh": [0, 0, 0, 30.0], "import_mwh": [10.0, 10.0, 10.0, 0]})
    e = calc.response_energy_from_balance(p, mwh=20, rte=1.0, soc0_frac=0.0)
    assert list(e) == pytest.approx([0, 0, 10.0, -10.0])  # 10 spilled as export, then 10 short
