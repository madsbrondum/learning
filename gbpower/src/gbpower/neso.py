"""NESO Data Portal (CKAN). Public, no API key.

Docs: https://www.neso.energy/data-portal/api-guidance
Resource IDs are looked up from the portal; if NESO re-publishes a dataset under a new
ID, update the constants below (or pass ``resource_id=``).
"""

from __future__ import annotations

from typing import Literal

import pandas as pd

from ._http import DateLike, get_json, to_date

BASE = "https://api.neso.energy/api/3/action"

# Enduring Auction Capability (EAC): the daily auction for response and reserve
# (Dynamic Containment/Moderation/Regulation, Balancing Reserve, Quick/Slow Reserve...).
EAC_RESULTS_SUMMARY = "596f29ac-0387-4ba4-a6d3-95c243140707"
EAC_RESULTS_BY_UNIT = "a63ab354-7e68-44c2-ad96-c6f920c30e85"
# Capacity Market register
CM_AUCTION_STATIC = "784fa703-1460-42cd-a8bb-fba4dcabac8d"

ANCILLARY_PRODUCTS = {
    "DCL": "Dynamic Containment low (response to low frequency)",
    "DCH": "Dynamic Containment high",
    "DML": "Dynamic Moderation low",
    "DMH": "Dynamic Moderation high",
    "DRL": "Dynamic Regulation low",
    "DRH": "Dynamic Regulation high",
    "PBR": "Positive Balancing Reserve",
    "NBR": "Negative Balancing Reserve",
    "PQR": "Positive Quick Reserve",
    "NQR": "Negative Quick Reserve",
    "PSR": "Positive Slow Reserve",
    "NSR": "Negative Slow Reserve",
}


def _sql(sql: str) -> list[dict]:
    data = get_json(f"{BASE}/datastore_search_sql", {"sql": sql})
    if not data.get("success"):
        raise RuntimeError(f"NESO query failed: {data.get('error')}")
    return data["result"]["records"]


def _quote(v: str) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _clean(records: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(records)
    return df.drop(columns=[c for c in ("_full_text", "_id") if c in df])


def ancillary_auction_results(
    start_date: DateLike,
    end_date: DateLike,
    products: list[str] | None = None,
    by_unit: bool = False,
    limit: int = 50_000,
) -> pd.DataFrame:
    """Clearing prices for NESO's response & reserve auctions (EAC).

    Summary (default): one row per auction product and delivery block with
    ``clearingPrice`` (£/MW/h) and ``clearedVolume`` (MW).
    ``by_unit=True``: accepted volume per unit and participant instead (large).

    Delivery dates are UK-local calendar days, inclusive, matched on ``deliveryStart``.
    Returned timestamps are UTC. (An EFA day runs 23:00–23:00 UK time, so the first
    4-hour block of EFA day D falls on calendar day D-1.)
    ``products`` filters on codes such as ``["DCH", "DCL", "PBR"]`` (see
    ``ANCILLARY_PRODUCTS``).
    """
    # The portal stores naive UTC strings; select whole UK-local days.
    lo = pd.Timestamp(to_date(start_date)).tz_localize("Europe/London").tz_convert("UTC")
    hi = (pd.Timestamp(to_date(end_date)) + pd.Timedelta(days=1)).tz_localize("Europe/London").tz_convert("UTC")
    fmt = "%Y-%m-%dT%H:%M:%S"
    resource = EAC_RESULTS_BY_UNIT if by_unit else EAC_RESULTS_SUMMARY
    where = [
        f'"deliveryStart" >= {_quote(lo.strftime(fmt))}',
        f'"deliveryStart" < {_quote(hi.strftime(fmt))}',
    ]
    if products:
        where.append('"auctionProduct" IN (' + ", ".join(_quote(p) for p in products) + ")")
    sql = (
        f'SELECT * FROM "{resource}" WHERE {" AND ".join(where)} '
        f'ORDER BY "deliveryStart", "auctionProduct" LIMIT {int(limit)}'
    )
    df = _clean(_sql(sql))
    if len(df) >= limit:
        raise RuntimeError(f"hit row limit {limit}; narrow the date range or products")
    if df.empty:
        return df
    for c in ("clearingPrice", "clearedVolume", "executedQuantity"):
        if c in df:
            df[c] = pd.to_numeric(df[c])
    for c in ("deliveryStart", "deliveryEnd"):
        df[c] = pd.to_datetime(df[c]).dt.tz_localize("UTC")
    return df.reset_index(drop=True)


def capacity_market_clearing_prices(
    auction: Literal["T-4", "T-1", "all"] = "all", include_pending: bool = False
) -> pd.DataFrame:
    """Capacity Market auction clearing prices (£/kW/year) with target and awarded MW.

    ``include_pending=True`` keeps auctions that have not yet cleared (no price yet).
    """
    data = get_json(f"{BASE}/datastore_search", {"resource_id": CM_AUCTION_STATIC, "limit": 1000})
    df = _clean(data["result"]["records"])
    df = df.rename(
        columns={
            "Auction Name": "auction",
            "Clearing Price_GBP per kW per year": "clearingPrice_GBP_per_kW_year",
            "Auction Target Capacity_MW": "targetCapacity_MW",
            "Total Volume of Agreements Awarded": "awardedCapacity_MW",
            "Base Period for the Agreement": "basePeriod",
        }
    )
    df = df[
        ["auction", "clearingPrice_GBP_per_kW_year", "targetCapacity_MW", "awardedCapacity_MW", "basePeriod"]
    ]
    df["deliveryYear"] = df["auction"].str.extract(r"^(\d{4}-\d{2})")
    df["auctionType"] = df["auction"].str.extract(r"\((T-\d|TA)\)")
    if auction != "all":
        df = df[df["auctionType"] == auction]
    if not include_pending:
        df = df[df["clearingPrice_GBP_per_kW_year"].notna()]
    return df.sort_values(["deliveryYear", "auctionType"]).reset_index(drop=True)
