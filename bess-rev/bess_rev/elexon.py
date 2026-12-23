"""Elexon Insights API (https://data.elexon.co.uk/bmrs/api/v1). No key needed.

Checked against the live API and its OpenAPI spec on 2026-12-23:
  * /balancing/physical, /balancing/acceptances and /balancing/pricing/market-index all
    reject from/to ranges over 7 days inclusive, so everything is paged in 6-day chunks.
  * from/to are inclusive and return anything overlapping, so chunk edges repeat rows;
    callers de-duplicate and clip.
  * /balancing/settlement/... endpoints take one settlement date per call.
  * /datasets/B1610/stream takes a settlement date range and a bmUnit and returns a bare
    list. It has data for secondary (V__) BM Units too.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd

from .calc import Window, chunk_ranges
from .http import Client

BASE = "https://data.elexon.co.uk/bmrs/api/v1"
UTC = timezone.utc


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")


def _frame(rows: list[dict], time_cols: tuple[str, ...]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    for c in time_cols:
        if c in df:
            df[c] = pd.to_datetime(df[c], utc=True)
    return df


def _chunked(client: Client, path: str, params: dict, window: Window) -> list[dict]:
    rows: list[dict] = []
    for a, b in chunk_ranges(window.start, window.end, 6):
        if a > datetime.now(UTC) and not client.offline:
            break  # nothing published yet
        q = dict(params, **{"from": _iso(a), "to": _iso(b), "format": "json"})
        rows += client.get_json(f"{BASE}{path}", q, incomplete_until=b)["data"]
    return rows


def physical_notifications(client: Client, bmu: str, window: Window) -> pd.DataFrame:
    """PN segments whose start lies inside the window."""
    rows = _chunked(client, "/balancing/physical", {"bmUnit": bmu, "dataset": "PN"}, window)
    df = _frame(rows, ("timeFrom", "timeTo"))
    if df.empty:
        return df
    df = df.drop_duplicates(subset=["timeFrom", "timeTo"])
    df = df[(df["timeFrom"] >= window.start) & (df["timeFrom"] < window.end)]
    return df.sort_values("timeFrom", ignore_index=True)


def acceptances(client: Client, bmu: str, window: Window) -> pd.DataFrame:
    """BOALF acceptance segments starting inside the window."""
    rows = _chunked(client, "/balancing/acceptances", {"bmUnit": bmu}, window)
    df = _frame(rows, ("timeFrom", "timeTo", "acceptanceTime"))
    if df.empty:
        return df
    df = df.drop_duplicates(subset=["acceptanceNumber", "timeFrom", "timeTo"])
    df = df[(df["timeFrom"] >= window.start) & (df["timeFrom"] < window.end)]
    return df.sort_values("timeFrom", ignore_index=True)


def market_index(client: Client, window: Window) -> pd.DataFrame:
    """Market Index Data price per settlement period (volume-weighted across providers).

    Periods with no traded volume have no price and are left out.
    """
    rows = _chunked(client, "/balancing/pricing/market-index", {}, window)
    df = _frame(rows, ("startTime",))
    cols = ["settlementDate", "settlementPeriod", "start", "price"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    df = df.drop_duplicates(subset=["startTime", "dataProvider"])
    df = df[(df["volume"] > 0) & (df["startTime"] >= window.start) & (df["startTime"] < window.end)].copy()
    df["pv"] = df["price"] * df["volume"]
    g = df.groupby(["settlementDate", "settlementPeriod", "startTime"], as_index=False)[["pv", "volume"]].sum()
    g["price"] = g["pv"] / g["volume"]
    return g.rename(columns={"startTime": "start"})[cols].sort_values("start", ignore_index=True)


def _day_end(d: date) -> datetime:
    return Window("", d, d).end


def _published_dates(window: Window) -> list[date]:
    today = datetime.now(UTC).date()
    return [d for d in window.settlement_dates if d <= today]


def system_prices(client: Client, window: Window) -> pd.DataFrame:
    """Imbalance (system) price per settlement period. GB has a single price: SSP == SBP."""
    rows: list[dict] = []
    for d in _published_dates(window) if not client.offline else window.settlement_dates:
        url = f"{BASE}/balancing/settlement/system-prices/{d.isoformat()}"
        try:
            rows += client.get_json(url, {"format": "json"}, incomplete_until=_day_end(d))["data"]
        except Exception:
            if not client.offline:
                raise
    df = _frame(rows, ("startTime",))
    cols = ["settlementDate", "settlementPeriod", "start", "price"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    df = df.rename(columns={"startTime": "start", "systemSellPrice": "price"})
    return df[cols].sort_values("start", ignore_index=True)


def bm_cashflows(client: Client, bmu: str, dates: list[date]) -> pd.DataFrame:
    """Indicative BM cashflows (EBOCF) and accepted volumes (BOAV) for the given dates.

    EBOCF is Elexon's own accepted volume x bid/offer price per settlement period, from the
    unit's point of view (positive = paid to the unit). Returns one row per date, period
    and side with columns cashflow (GBP) and volume (MWh).
    """
    recs = []
    for d in dates:
        for side in ("offer", "bid"):
            cf = client.get_json(
                f"{BASE}/balancing/settlement/indicative/cashflows/all/{side}/{d.isoformat()}",
                {"bmUnit": bmu, "format": "json"},
                incomplete_until=_day_end(d),
            )["data"]
            vol = client.get_json(
                f"{BASE}/balancing/settlement/acceptance/volumes/all/{side}/{d.isoformat()}",
                {"bmUnit": bmu, "format": "json"},
                incomplete_until=_day_end(d),
            )["data"]
            vols: dict[int, float] = {}
            for v in vol:
                vols[v["settlementPeriod"]] = vols.get(v["settlementPeriod"], 0.0) + (v["totalVolumeAccepted"] or 0.0)
            for c in cf:
                sp = c["settlementPeriod"]
                recs.append(
                    {
                        "settlementDate": c["settlementDate"],
                        "settlementPeriod": sp,
                        "side": side,
                        "cashflow": c["totalCashflow"] or 0.0,
                        "volume": vols.get(sp, 0.0),
                    }
                )
    return pd.DataFrame(recs, columns=["settlementDate", "settlementPeriod", "side", "cashflow", "volume"])


def bmu_reference(client: Client) -> pd.DataFrame:
    """Full BMU reference list (large; cached like everything else)."""
    return pd.DataFrame(client.get_json(f"{BASE}/reference/bmunits/all"))


def find_bmus(client: Client, text: str) -> pd.DataFrame:
    """Search the reference list by Elexon id, NGC name, lead party or unit name."""
    ref = bmu_reference(client)
    cols = ["elexonBmUnit", "nationalGridBmUnit", "leadPartyName", "bmUnitName", "bmUnitType", "fuelType", "gspGroupName"]
    t = text.lower()
    mask = pd.Series(False, index=ref.index)
    for c in ("elexonBmUnit", "nationalGridBmUnit", "leadPartyName", "bmUnitName"):
        mask |= ref[c].fillna("").str.lower().str.contains(t, regex=False)
    return ref.loc[mask, cols].reset_index(drop=True)


def bmu_info(client: Client, bmu: str) -> tuple[str, str] | None:
    """(NGC name, BMU type) for an Elexon BMU id, or None if the id is unknown.

    Type "V" is a secondary (Virtual Lead Party) BM Unit.
    """
    ref = bmu_reference(client)
    hit = ref.loc[ref["elexonBmUnit"] == bmu]
    return None if hit.empty else (hit["nationalGridBmUnit"].iloc[0], hit["bmUnitType"].iloc[0])


def metered_volumes(client: Client, bmu: str, window: Window) -> pd.DataFrame:
    """Settlement metered volume (B1610) per settlement period, MWh, export positive.

    Published about a week after delivery and revised by later settlement runs, so recent
    days are missing. Columns: settlementDate, settlementPeriod, metered_mwh, run.
    """
    first, last = window.settlement_dates[0], window.settlement_dates[-1]
    rows = client.get_json(
        f"{BASE}/datasets/B1610/stream",
        {"settlementDateFrom": first.isoformat(), "settlementDateTo": last.isoformat(), "bmUnit": bmu},
        incomplete_until=window.end + pd.Timedelta(days=35),
    )
    cols = ["settlementDate", "settlementPeriod", "metered_mwh", "run"]
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=cols)
    df = df.sort_values("publishTime").drop_duplicates(subset=["settlementDate", "settlementPeriod"], keep="last")
    df = df.rename(columns={"quantity": "metered_mwh", "settlementRunType": "run"})
    return df[cols].sort_values(["settlementDate", "settlementPeriod"], ignore_index=True)
