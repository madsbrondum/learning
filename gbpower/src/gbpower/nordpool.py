"""Nord Pool day-ahead auction prices for GB (N2EX).

Uses the public JSON endpoint behind Nord Pool's Data Portal website. It needs no key,
but it is not a contracted API: Nord Pool's terms restrict commercial redistribution,
and the endpoint can change. For production use, Nord Pool sells an authenticated
Market Data API. The EPEX GB day-ahead auctions are not publicly available.
"""

from __future__ import annotations

import pandas as pd

from ._http import DateLike, date_range, get_json

URL = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices"


def day_ahead_prices(
    start_date: DateLike,
    end_date: DateLike,
    market: str = "N2EX_DayAhead",
    area: str = "UK",
    currency: str = "GBP",
) -> pd.DataFrame:
    """Hourly N2EX day-ahead clearing price (£/MWh) for GB.

    ``start_date``/``end_date`` are delivery dates as Nord Pool labels them (CET days,
    i.e. 23:00–23:00 UK time), inclusive. Returns one row per delivery hour with UTC
    ``deliveryStart``/``deliveryEnd``.
    """
    rows: list[dict] = []
    for d in date_range(start_date, end_date):
        data = get_json(
            URL,
            {"date": d.isoformat(), "market": market, "deliveryArea": area, "currency": currency},
        )
        if not data:
            continue  # 204: not published yet (results come out ~10:00 UK on D-1)
        for e in data.get("multiAreaEntries", []):
            rows.append(
                {
                    "deliveryDate": d.isoformat(),
                    "deliveryStart": e["deliveryStart"],
                    "deliveryEnd": e["deliveryEnd"],
                    "price": e["entryPerArea"].get(area),
                    "currency": currency,
                    "market": market,
                }
            )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    for c in ("deliveryStart", "deliveryEnd"):
        df[c] = pd.to_datetime(df[c], utc=True)
    return df.sort_values("deliveryStart").reset_index(drop=True)
