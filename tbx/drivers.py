"""Spread drivers for the TBx overview. Every source is optional: one that
fails is listed in "missing" and the rest still load.

Great Britain   Elexon: demand forecast (TSDF) and wind forecast (WINDFOR),
                the last forecast issued for each hour. National Gas: SAP.
CWE             Nord Pool day-ahead scheduled flows (net import per zone).
Germany         Energy-Charts day-ahead wind and solar forecast.
"""
import csv, io, json, statistics, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

CET = ZoneInfo("Europe/Berlin")
ELEXON = "https://data.elexon.co.uk/bmrs/api/v1/forecast"
FLOW = "https://dataportal-api.nordpoolgroup.com/api/DayAheadFlow"
GAS = "https://data.nationalgas.com/api/find-gas-data-download"
EC = "https://api.energy-charts.info/public_power_forecast"
UA = {"User-Agent": "tbx-overview/1.0"}


def get(url, params=None, attempts=3):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == attempts - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == attempts - 1:
                raise
        time.sleep(2 ** attempt)


def by_day(points, days, stat):
    """points: {aware datetime at the start of an hour: value}. Returns
    {day: stat(the day's hourly values)} for CET days with at least 23 hours."""
    out = {}
    for d in days:
        t0 = datetime(d.year, d.month, d.day, tzinfo=CET).astimezone(timezone.utc)
        v = [points[t0 + timedelta(hours=h)] for h in range(25)
             if (t0 + timedelta(hours=h)).astimezone(CET).date() == d and t0 + timedelta(hours=h) in points]
        if len(v) >= 23:
            out[d] = stat(v)
    return out


def hourly(rows):
    """[(iso start, value)] at any resolution -> {hour start: mean}."""
    h = {}
    for t, v in rows:
        if v is not None:
            t = datetime.fromisoformat(t.replace("Z", "+00:00")).replace(minute=0)
            h.setdefault(t, []).append(v)
    return {t: statistics.fmean(v) for t, v in h.items()}


def gb_wind(days):
    d = json.loads(get(f"{ELEXON}/generation/wind/latest", {
        "from": f"{days[0] - timedelta(days=1)}T00:00Z", "to": f"{days[-1] + timedelta(days=1)}T00:00Z", "format": "json"}))
    return hourly((r["startTime"], r["generation"] / 1000) for r in d["data"])


def gb_demand(days):
    rows, a, end = [], days[0] - timedelta(days=1), days[-1] + timedelta(days=1)
    while a < end:  # the API serves at most 7 days a call
        b = min(a + timedelta(days=6), end)
        d = json.loads(get(f"{ELEXON}/demand/day-ahead/latest", {"from": f"{a}T00:00Z", "to": f"{b}T00:00Z", "format": "json"}))
        rows += [(r["startTime"], r["transmissionSystemDemand"] and r["transmissionSystemDemand"] / 1000) for r in d["data"]]
        a = b
    return hourly(rows)


def gb_gas(days):
    """{gas day: System Average Price in GBP/MWh of gas}. Published the next morning."""
    text = get(GAS, {"applicableFor": "Y", "dateFrom": str(days[0] - timedelta(days=5)), "dateTo": str(days[-1]),
                     "dateType": "GASDAY", "latestFlag": "Y", "ids": "PUBOB603", "type": "CSV"}).decode()
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        out[datetime.strptime(r["Applicable For"], "%d/%m/%Y").date()] = float(r["Value"]) * 10  # p/kWh
    if not out:
        raise ValueError("no gas prices returned")
    return out


def flow(day, area):
    """{hour: net import in GW} from the day-ahead schedule, or {} if not out."""
    body = get(FLOW, {"date": str(day), "market": "DayAhead", "deliveryArea": area})
    if not body:
        return {}
    return hourly((f["deliveryStart"], f["totalNetPosition"] / 1000) for f in json.loads(body)["flows"])


def de_forecast(days, kind):
    d = json.loads(get(EC, {"country": "de", "production_type": kind, "forecast_type": "day-ahead",
                            "start": str(days[0] - timedelta(days=1)), "end": str(days[-1] + timedelta(days=1))}, attempts=2))
    rows = [(datetime.fromtimestamp(t, timezone.utc).isoformat(), v and v / 1000)
            for t, v in zip(d["unix_seconds"], d["forecast_values"])]
    h = hourly(rows)
    if not h or not all(0 <= v < 120 for v in h.values()):
        raise ValueError(f"implausible {kind} forecast")
    return h


def gather(day, days, tb2, cwe, price):
    """days: the comparison days then the delivery day. tb2 and price (daily
    average, EUR/MWh): {market: {day: value}}.
    Returns {"rows": [...], "missing": [...]}; each row compares the delivery
    day with the average of the comparison days and gives r against TB2."""
    rows, missing, past = [], [], days[:-1]

    def add(group, name, unit, series, market, note=""):
        if day not in series:
            missing.append(f"{group}: {name} (nothing for {day} yet)")
            return
        pairs = [(series[d], tb2[market][d]) for d in past if d in series and d in tb2[market]]
        hist = [a for a, _ in pairs]
        r = None
        if len(pairs) >= 20 and len(set(hist)) > 1:
            r = round(statistics.correlation(hist, [b for _, b in pairs]), 2)
        rows.append({"group": group, "name": name, "unit": unit, "day": round(series[day], 2),
                     "avg": round(statistics.fmean(hist), 2) if hist else None, "n": len(hist), "r": r, "note": note})

    def attempt(label, fn):
        try:
            return fn()
        except Exception as e:  # one dead source must not stop the report
            missing.append(f"{label}: {type(e).__name__} {e}"[:160])

    gb = "Great Britain"
    for area, name in {"GB": gb, **cwe}.items():
        add(name, "Day-ahead price, average", "€/MWh", price[area], area)
    wind = attempt("GB wind forecast", lambda: gb_wind(days))
    dem = attempt("GB demand forecast", lambda: gb_demand(days))
    if wind:
        add(gb, "Wind forecast, average", "GW", by_day(wind, days, statistics.fmean), "GB")
    if dem:
        add(gb, "Demand forecast, average", "GW", by_day(dem, days, statistics.fmean), "GB")
    if wind and dem:
        res = {t: dem[t] - wind[t] for t in dem if t in wind}
        add(gb, "Demand minus wind, highest hour", "GW", by_day(res, days, max), "GB")
        add(gb, "Demand minus wind, lowest hour", "GW", by_day(res, days, min), "GB")
        add(gb, "Demand minus wind, swing in the day", "GW", by_day(res, days, lambda v: max(v) - min(v)), "GB")
    gas = attempt("GB gas price", lambda: gb_gas(days))
    if gas:
        last = max(gas)
        filled = {d: gas[max(g for g in gas if g <= d)] for d in days if any(g <= d for g in gas)}
        add(gb, "Gas price (NBP system average)", "£/MWh", filled, "GB", f"latest published gas day: {last:%d %b}")

    def flows(area):
        with ThreadPoolExecutor(4) as pool:
            got = {}
            for h in pool.map(lambda d: flow(d, area), days):
                got.update(h)
        return got

    for area, name in cwe.items():
        f = attempt(f"{name} flows", lambda: flows(area))
        if f:
            add(name, "Net import, average", "GW", by_day(f, days, statistics.fmean), area, "negative = net export")
            add(name, "Net import, swing in the day", "GW", by_day(f, days, lambda v: max(v) - min(v)), area)

    de = {k: attempt("German wind and solar forecasts", lambda: de_forecast(days, k)) for k in ("wind_onshore", "wind_offshore", "solar")}
    if de["wind_onshore"] and de["wind_offshore"]:
        w = {t: v + de["wind_offshore"][t] for t, v in de["wind_onshore"].items() if t in de["wind_offshore"]}
        add("Germany", "Wind forecast, average", "GW", by_day(w, days, statistics.fmean), "GER")
    if de["solar"]:
        add("Germany", "Solar forecast, peak hour", "GW", by_day(de["solar"], days, max), "GER")
    order = [gb, *cwe.values()]
    rows.sort(key=lambda r: order.index(r["group"]))  # stable: keeps each market together
    return {"rows": rows, "missing": missing}
