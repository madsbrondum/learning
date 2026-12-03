"""Elexon Insights Solution (BMRS) API. Public, no API key.

Docs: https://bmrs.elexon.co.uk/api-documentation
"""

from __future__ import annotations

from datetime import timedelta
from typing import Iterable, Literal

import pandas as pd

from ._http import DateLike, date_range, get_json, iso_z, periods_in_day, time_chunks, to_date, to_utc

BASE = "https://data.elexon.co.uk/bmrs/api/v1"

# Per-request window limits enforced by the API (both bounds are inclusive).
_ONE_DAY = timedelta(days=1)
_SEVEN_DAYS = timedelta(days=7)


def _frame(rows: list[dict], time_cols: Iterable[str] = ()) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    for c in time_cols:
        if c in df:
            df[c] = pd.to_datetime(df[c], utc=True)
    return df


def _chunked(
    path: str,
    start: DateLike,
    end: DateLike,
    max_span: timedelta,
    extra: dict | None = None,
) -> list[dict]:
    rows: list[dict] = []
    for a, b in time_chunks(start, end, max_span):
        params = {"from": iso_z(a), "to": iso_z(b), "format": "json", **(extra or {})}
        rows.extend(get_json(f"{BASE}{path}", params).get("data", []))
    return rows


# --------------------------------------------------------------------------- #
# Imbalance prices and net imbalance volume
# --------------------------------------------------------------------------- #

_SYSTEM_PRICE_COLS = [
    "settlementDate",
    "settlementPeriod",
    "startTime",
    "systemSellPrice",
    "systemBuyPrice",
    "netImbalanceVolume",
    "priceDerivationCode",
    "reserveScarcityPrice",
    "bsadDefaulted",
    "totalAcceptedOfferVolume",
    "totalAcceptedBidVolume",
    "createdDateTime",
]


def imbalance_prices(start_date: DateLike, end_date: DateLike, full: bool = False) -> pd.DataFrame:
    """System imbalance prices (SSP/SBP) per settlement period, plus NIV.

    Since P305 (Nov 2015) GB runs a single imbalance price, so SSP == SBP except in
    rare cases. ``netImbalanceVolume`` (MWh) > 0 means the system was short.
    Dates are settlement dates (Europe/London), inclusive.
    """
    rows: list[dict] = []
    for d in date_range(start_date, end_date):
        data = get_json(f"{BASE}/balancing/settlement/system-prices/{d.isoformat()}", {"format": "json"})
        rows.extend(data.get("data", []))
    df = _frame(rows, ["startTime", "createdDateTime"])
    if df.empty:
        return df
    if not full:
        df = df[[c for c in _SYSTEM_PRICE_COLS if c in df]]
    return df.sort_values("startTime").reset_index(drop=True)


def net_imbalance_volume(start_date: DateLike, end_date: DateLike) -> pd.DataFrame:
    """Outturn net imbalance volume (NIV, MWh) per settlement period. > 0 = system short."""
    df = imbalance_prices(start_date, end_date)
    return df[["settlementDate", "settlementPeriod", "startTime", "netImbalanceVolume"]]


def indicated_imbalance(
    boundary: Literal["N", "B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B9", "B10"] | None = "N",
) -> pd.DataFrame:
    """NESO's latest day-ahead *forecast* of indicated imbalance, generation, demand, margin (MW).

    Forward-looking, published from the latest submitted physical notifications.
    ``boundary='N'`` is the national figure.
    """
    data = get_json(f"{BASE}/forecast/indicated/day-ahead", {"format": "json"})
    df = _frame(data.get("data", []), ["startTime", "publishTime"])
    if boundary and not df.empty:
        df = df[df["boundary"] == boundary]
    return df.reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Market Index Data (MID) – the short-term traded VWAP used in imbalance pricing
# --------------------------------------------------------------------------- #


def market_index_prices(
    start: DateLike,
    end: DateLike,
    provider: Literal["APXMIDP", "N2EXMIDP"] | None = "APXMIDP",
) -> pd.DataFrame:
    """Market Index Data: half-hourly volume-weighted price (£/MWh) and volume (MWh)
    of short-term trades, reported by the market index data providers.

    ``APXMIDP`` (EPEX Spot) carries the volume; ``N2EXMIDP`` (Nord Pool) is usually 0.
    ``start`` (inclusive) and ``end`` (exclusive) are UTC timestamps; bare dates mean
    midnight UTC.
    """
    extra = {"dataProviders": provider} if provider else None
    rows = _chunked("/balancing/pricing/market-index", start, end, _SEVEN_DAYS, extra)
    df = _frame(rows, ["startTime"])
    if df.empty:
        return df
    df = df[df["startTime"] < to_utc(end)]  # API treats `to` as inclusive
    return (
        df.drop_duplicates(["startTime", "dataProvider"])
        .sort_values(["startTime", "dataProvider"])
        .reset_index(drop=True)
    )


def vwap(mid: pd.DataFrame, freq: str = "D") -> pd.DataFrame:
    """Aggregate Market Index Data to a volume-weighted average price per ``freq``
    (pandas offset alias, e.g. 'D', 'h', 'W'). Periods with zero volume are ignored.
    Daily buckets are Europe/London days.
    """
    df = mid[mid["volume"] > 0].copy()
    if df.empty:
        return pd.DataFrame(columns=["vwap", "volume"])
    df["pv"] = df["price"] * df["volume"]
    local = df.set_index(df["startTime"].dt.tz_convert("Europe/London"))
    g = local.groupby(pd.Grouper(freq=freq))[["pv", "volume"]].sum()
    g = g[g["volume"] > 0]
    g["vwap"] = g["pv"] / g["volume"]
    return g[["vwap", "volume"]]


# --------------------------------------------------------------------------- #
# Balancing Mechanism
# --------------------------------------------------------------------------- #


def bm_activations(
    start: DateLike, end: DateLike, bm_units: Iterable[str] | None = None
) -> pd.DataFrame:
    """Bid-Offer Acceptance Level Flagged (BOALF): every BM instruction issued by NESO.

    Each row is a segment of an acceptance: the unit is instructed from ``levelFrom``
    to ``levelTo`` (MW) between ``timeFrom`` and ``timeTo``. Flags: ``soFlag`` (system
    action), ``storFlag``, ``rrFlag``, ``deemedBoFlag``. No prices; use
    :func:`bm_accepted_stack` for priced, settled volumes.
    """
    extra = {"bmUnit": list(bm_units)} if bm_units else None
    rows = _chunked("/datasets/BOALF", start, end, _ONE_DAY, extra)
    df = _frame(rows, ["timeFrom", "timeTo", "acceptanceTime"])
    if df.empty:
        return df
    return (
        df.drop_duplicates(["bmUnit", "acceptanceNumber", "timeFrom", "timeTo"])
        .sort_values(["acceptanceTime", "bmUnit", "timeFrom"])
        .reset_index(drop=True)
    )


def bm_accepted_stack(
    settlement_date: DateLike,
    periods: Iterable[int] | None = None,
    side: Literal["offer", "bid", "both"] = "both",
) -> pd.DataFrame:
    """Settlement imbalance price stack (ISPSTACK): accepted BM volumes with their
    original and final prices, and the volumes flagged/tagged in the imbalance price
    calculation. Offers have positive volume, bids negative.

    One API call per period and side, so a full day with ``side='both'`` is 96 calls
    (92/100 on clock-change days).
    """
    sides = ["offer", "bid"] if side == "both" else [side]
    day = to_date(settlement_date)
    d = day.isoformat()
    rows: list[dict] = []
    for p in periods or range(1, periods_in_day(day) + 1):
        for s in sides:
            data = get_json(f"{BASE}/balancing/settlement/stack/all/{s}/{d}/{p}", {"format": "json"})
            batch = data.get("data", [])
            for r in batch:
                r["side"] = s
            rows.extend(batch)
    df = _frame(rows, ["startTime", "createdDateTime"])
    if df.empty:
        return df
    return df.sort_values(["settlementPeriod", "side", "sequenceNumber"]).reset_index(drop=True)


def balancing_services_adjustments(start: DateLike, end: DateLike) -> pd.DataFrame:
    """DISBSAD: costs (£) and volumes (MWh) of balancing actions taken outside the BM
    (trades, ancillary/STOR/BR utilisation etc.) that feed the imbalance price.
    """
    rows = _chunked("/datasets/DISBSAD", start, end, _ONE_DAY)
    df = _frame(rows)
    if df.empty:
        return df
    df = df.drop_duplicates(["settlementDate", "settlementPeriod", "id"])
    df["price"] = df["cost"] / df["volume"].where(df["volume"] != 0)
    return df.sort_values(["settlementDate", "settlementPeriod", "id"]).reset_index(drop=True)
