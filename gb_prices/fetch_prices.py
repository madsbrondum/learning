"""Fetch GB power prices as hourly UTC series, in GBP/MWh.

day_ahead(start, end)     N2EX day-ahead auction, from Nord Pool. The real thing, but
                          only about the last two months are public.
market_index(start, end)  APX market index, from Elexon. Years of history, but it is an
                          index of short-term trades, not the day-ahead auction price.
gas_price(start, end)     System Average Price (SAP) of gas, daily, from National Gas.
                          Each gas day is published at about 11:40 the next morning.
"""

import io
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pandas as pd
import requests

NORD_POOL = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices"
ELEXON = "https://data.elexon.co.uk/bmrs/api/v1/balancing/pricing/market-index"
NATIONAL_GAS = "https://data.nationalgas.com/api/find-gas-data-download"


def _get(url, params, attempts=4):
    for attempt in range(1, attempts + 1):
        try:
            r = requests.get(url, params=params, timeout=60)
            if r.status_code != 429 and r.status_code < 500:
                return r
            problem = f"HTTP {r.status_code}"
        except (requests.ConnectionError, requests.Timeout) as e:
            problem = str(e)
        if attempt < attempts:
            time.sleep(2**attempt)
    raise RuntimeError(f"gave up on {url}: {problem}")


def _day_ahead_one(day):
    r = _get(NORD_POOL, {"date": day.isoformat(), "market": "N2EX_DayAhead",
                         "deliveryArea": "UK", "currency": "GBP"})
    if r.status_code in (204, 401):  # not published yet / older than the public window
        return {}
    r.raise_for_status()
    return {e["deliveryStart"]: e["entryPerArea"]["UK"]
            for e in r.json()["multiAreaEntries"]}


def day_ahead(start, end):
    """Delivery dates start..end inclusive; days that are not public are left out."""
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    with ThreadPoolExecutor(4) as pool:
        prices = {t: p for part in pool.map(_day_ahead_one, days) for t, p in part.items()}
    s = pd.Series(prices, dtype="float64", name="day_ahead")
    s.index = pd.to_datetime(s.index, utc=True)
    return s.sort_index().resample("h").mean().rename_axis("time_utc")


def _market_index_week(start, end):
    r = _get(ELEXON, {"from": f"{start}T00:00Z", "to": f"{end}T23:30Z",
                      "dataProviders": "APXMIDP"})
    r.raise_for_status()
    return r.json()["data"]


def market_index(start, end):
    """UTC days start..end inclusive. Half-hours are averaged; no-trade ones dropped."""
    weeks = []
    while start <= end:
        stop = min(start + timedelta(days=6), end)
        weeks.append((start, stop))
        start = stop + timedelta(days=1)
    with ThreadPoolExecutor(4) as pool:
        rows = [row for part in pool.map(lambda w: _market_index_week(*w), weeks)
                for row in part]
    df = pd.DataFrame(rows)
    df = df[(df["dataProvider"] == "APXMIDP") & (df["volume"] > 0)]
    s = df.set_index(pd.to_datetime(df["startTime"], utc=True))["price"].astype("float64")
    s = s[~s.index.duplicated()].sort_index()
    return s.resample("h").mean().rename("market_index").rename_axis("time_utc")


def gas_price(start, end):
    """Gas days start..end inclusive, in GBP/MWh of gas, stamped 00:00 UTC."""
    r = _get(NATIONAL_GAS, {
        "applicableFor": "Y", "dateFrom": start.isoformat(),
        "dateTo": end.isoformat(), "dateType": "GASDAY", "latestFlag": "Y",
        "ids": "PUBOB603", "type": "CSV"})
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    days = pd.to_datetime(df["Applicable For"], format="%d/%m/%Y", utc=True)
    # Published in pence per kWh; 1 p/kWh = 10 GBP/MWh
    s = (df["Value"].astype("float64") * 10).set_axis(days).sort_index()
    return s.rename("gas").rename_axis("time_utc")
