"""NESO data portal (CKAN) - EAC auction results by unit. No key needed.

Checked against the live API on 2026-12-23:
  * deliveryStart/deliveryEnd are UTC. In BST the first EFA block starts 22:00 (seen on
    2026-03-31), in GMT 23:00, i.e. always 23:00 local.
  * Response products (DCL DCH DML DMH DRL DRH) clear in EFA blocks: 4 h, but 5 h (and
    presumably 3 h) on clock-change days. Reserve products (PBR NBR PQR NQR PSR NSR) are
    30-minute rows. Row duration is therefore always computed from the row.
  * clearingPrice is GBP/MW/h for both; it can be negative.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pandas as pd

from .calc import Window
from .http import Client

BASE = "https://api.neso.energy/api/3/action"
RESULTS_BY_UNIT = "a63ab354-7e68-44c2-ad96-c6f920c30e85"
PAGE = 5000
UTC = timezone.utc
_SAFE = re.compile(r"^[A-Za-z0-9_\-]+$")

COLUMNS = [
    "auctionUnit",
    "serviceType",
    "auctionProduct",
    "executedQuantity",
    "clearingPrice",
    "deliveryStart",
    "deliveryEnd",
    "unitResultID",
]


def _ts(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def _sql(client: Client, sql: str, incomplete_until: datetime | None) -> list[dict]:
    res = client.get_json(f"{BASE}/datastore_search_sql", {"sql": sql}, incomplete_until=incomplete_until)
    if not res.get("success"):
        raise RuntimeError(f"NESO query failed: {res}")
    return res["result"]["records"]


def unit_results(client: Client, auction_unit: str, window: Window) -> pd.DataFrame:
    """All auction results for one unit with deliveryStart inside the EFA window."""
    if not _SAFE.match(auction_unit):
        raise ValueError(f"unexpected characters in auction unit {auction_unit!r}")
    cols = ",".join(f'"{c}"' for c in COLUMNS)
    rows: list[dict] = []
    offset = 0
    while True:
        sql = (
            f'SELECT {cols} FROM "{RESULTS_BY_UNIT}" '
            f"WHERE \"auctionUnit\"='{auction_unit}' "
            f"AND \"deliveryStart\">='{_ts(window.efa_start)}' AND \"deliveryStart\"<'{_ts(window.efa_end)}' "
            f'ORDER BY "deliveryStart","unitResultID" LIMIT {PAGE} OFFSET {offset}'
        )
        page = _sql(client, sql, window.efa_end)
        rows += page
        if len(page) < PAGE:
            break
        offset += PAGE
    df = pd.DataFrame(rows, columns=COLUMNS)
    for c in ("executedQuantity", "clearingPrice"):
        df[c] = pd.to_numeric(df[c])
    for c in ("deliveryStart", "deliveryEnd"):
        df[c] = pd.to_datetime(df[c]).dt.tz_localize("UTC")
    return df.drop_duplicates(subset=["unitResultID"]).reset_index(drop=True)


def published_until(client: Client, window: Window) -> dict[str, datetime]:
    """Latest deliveryEnd published per serviceType, across all units, inside the window.

    This is how far the auction data reaches, whether or not our unit won anything.
    """
    sql = (
        f'SELECT "serviceType", MAX("deliveryEnd") AS m FROM "{RESULTS_BY_UNIT}" '
        f"WHERE \"deliveryStart\">='{_ts(window.efa_start)}' AND \"deliveryStart\"<'{_ts(window.efa_end)}' "
        f'GROUP BY "serviceType"'
    )
    out = {}
    for r in _sql(client, sql, window.efa_end):
        out[r["serviceType"]] = datetime.fromisoformat(r["m"]).replace(tzinfo=UTC)
    return out
