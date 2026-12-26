"""Fetch GB power prices and what drives them, as UTC series.

Power prices are hourly, in GBP/MWh.

day_ahead(start, end)     N2EX day-ahead auction, from Nord Pool. The real thing, but
                          only about the last two months are public.
market_index(start, end)  APX market index, from Elexon. Years of history, but it is an
                          index of short-term trades, not the day-ahead auction price.
gas_price(start, end)     System Average Price (SAP) of gas, daily, from National Gas.
                          Each gas day is published at about 11:40 the next morning.
carbon_price()            UK allowance (UKA), monthly average in GBP/tCO2, from GOV.UK.
                          Published around the 10th to 14th of the following month.
demand_forecast(start, end)
                          National demand forecast in GW, hourly, from Elexon (made by
                          NESO), as it stood at 09:15 UK time on the day before delivery.
availability(start, end)  Nuclear and interconnector capacity expected to be usable, in
                          GW, daily, from Elexon, as it stood on the evening two days
                          before delivery.
neighbour_prices(start)   Day-ahead prices in EUR/MWh, hourly, for the six countries GB
                          has cables to, from Ember (CC BY 4.0). Norway and Denmark are
                          national averages across their price zones.
"""

import html
import io
import re
import zipfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pandas as pd
import requests

NORD_POOL = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices"
ELEXON = "https://data.elexon.co.uk/bmrs/api/v1/balancing/pricing/market-index"
NATIONAL_GAS = "https://data.nationalgas.com/api/find-gas-data-download"
DEMAND = "https://data.elexon.co.uk/bmrs/api/v1/datasets/NDF"
AVAILABILITY = "https://data.elexon.co.uk/bmrs/api/v1/datasets/FOU2T14D"
EMBER = (
    "https://storage.googleapis.com/emb-prod-bkt-publicdata/public-downloads/"
    "price/outputs/european_wholesale_electricity_price_data_hourly.zip"
)
NEIGHBOURS = ["France", "Netherlands", "Belgium", "Norway", "Denmark", "Ireland"]
GOV_UK_CARBON = (
    "https://www.gov.uk/api/content/government/publications/"
    "taking-part-in-the-uk-emissions-trading-scheme-markets/"
    "cost-containment-mechanism-ccm-trigger-prices-and-average-monthly-prices-full-table"
)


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


def carbon_price():
    """Every published month, stamped with the first day of the month it covers.

    Each table row is named after the month *following* a run of 3 or 6 monthly
    averages, so the last price in the row belongs to the month before it.
    """
    r = _get(GOV_UK_CARBON, {})
    r.raise_for_status()
    prices = {}
    for row in re.findall(r"<tr.*?</tr>", r.json()["details"]["body"], re.S):
        cells = [html.unescape(re.sub("<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if not cells or not re.fullmatch(r"[A-Z][a-z]{2}-\d\d", cells[0]):
            continue
        after = pd.to_datetime(cells[0], format="%b-%y").to_period("M")
        averages = cells[4:-1]
        for i, text in enumerate(averages):
            if not text.startswith("£"):  # "TBD"
                continue
            month, price = after - (len(averages) - i), float(text[1:])
            if prices.setdefault(month, price) != price:
                raise ValueError(f"GOV.UK gives two prices for {month}")
    if not prices:
        raise ValueError("no carbon prices found: has the GOV.UK table changed?")
    s = pd.Series(prices, name="carbon").sort_index()
    s.index = s.index.to_timestamp().tz_localize("UTC")
    return s.rename_axis("time_utc")


def _demand_one(day):
    """Latest forecast for each half-hour of one delivery day, seen from the auction."""
    def uk(d, clock):
        return pd.Timestamp(f"{d} {clock}", tz="Europe/London").tz_convert("UTC")

    before = day - timedelta(days=1)
    # The 08:45 run covers delivery from 05:00; the 08:15 one covers the hours before.
    r = _get(DEMAND, {
        "publishDateTimeFrom": f"{uk(before, '08:00'):%Y-%m-%dT%H:%MZ}",
        "publishDateTimeTo": f"{uk(before, '09:15'):%Y-%m-%dT%H:%MZ}",
        "format": "json"})
    r.raise_for_status()
    df = pd.DataFrame(r.json()["data"])
    if df.empty:
        return pd.Series(dtype="float64")
    df = df[df["boundary"] == "N"]
    start, published = (pd.to_datetime(df[c], utc=True)
                        for c in ["startTime", "publishTime"])
    keep = ((published <= uk(before, "09:15"))
            & (start >= uk(before, "23:00")) & (start < uk(day, "23:00")))
    df = df.assign(start=start, published=published)[keep].sort_values("published")
    return df.drop_duplicates("start", keep="last").set_index("start")["demand"] / 1000


def demand_forecast(start, end):
    """Delivery days start..end inclusive (23:00 to 23:00 UK time)."""
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    with ThreadPoolExecutor(4) as pool:
        parts = [p for p in pool.map(_demand_one, days) if len(p)]
    s = pd.concat(parts).sort_index().astype("float64")
    return s.resample("h").mean().rename("demand").rename_axis("time_utc")


def _availability_one(day):
    # Published hourly, from two days ahead. After 22:00 UTC in summer the UK date has
    # moved on and the day we want has dropped out, so stop at 21:30.
    published = day - timedelta(days=2)
    r = _get(AVAILABILITY, {
        "publishDateTimeFrom": f"{published}T18:30Z",
        "publishDateTimeTo": f"{published}T21:30Z", "format": "json"})
    r.raise_for_status()
    df = pd.DataFrame(r.json()["data"])
    if df.empty:
        return None
    df = df[df["forecastDate"] == day.isoformat()]
    df = df[df["publishTime"] == df["publishTime"].max()]
    if df.empty:
        return None
    usable = df.set_index("fuelType")["outputUsable"].astype("float64") / 1000
    links = usable[usable.index.str.startswith("INT")]
    return {"time_utc": pd.Timestamp(day, tz="UTC"),
            "nuclear": usable["NUCLEAR"], "interconnectors": links.sum()}


def availability(start, end):
    """Delivery days start..end inclusive, stamped 00:00 UTC."""
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    with ThreadPoolExecutor(4) as pool:
        rows = [row for row in pool.map(_availability_one, days) if row]
    return pd.DataFrame(rows).set_index("time_utc")


def neighbour_prices(start):
    """Every hour from `start` (a date) to the latest published, one column a country."""
    r = _get(EMBER, {})
    r.raise_for_status()
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    columns = {}
    for country in NEIGHBOURS:
        df = pd.read_csv(archive.open(f"{country}.csv"))
        times = pd.to_datetime(df["Datetime (UTC)"], utc=True)
        prices = df["Price (EUR/MWhe)"].astype("float64").set_axis(times)
        columns[country.lower()] = prices[~prices.index.duplicated()]
    # Ember leaves missing hours out: put them back as blanks
    out = pd.DataFrame(columns).sort_index().asfreq("h")
    return out[out.index >= pd.Timestamp(start, tz="UTC")].rename_axis("time_utc")
