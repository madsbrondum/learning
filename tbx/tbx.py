"""Daily TBx spreads for GB and CWE from Nord Pool's public day-ahead prices.

    python3 tbx.py OUT.html                 fetch everything, write the page and facts.json
    python3 tbx.py OUT.html REPORT.txt      same data (reuses facts.json), with a written report

REPORT.txt is plain text: the first line is its headline, blank lines separate paragraphs.

TBx = sum of the x dearest hours minus sum of the x cheapest hours of the
delivery day: gross EUR per MW per day, perfect foresight, no losses.
Nord Pool serves roughly the last two months without a login, so every run
rebuilds the history; data/ is only a cache of days already final.
"""
import json, statistics, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import drivers

HERE = Path(__file__).resolve().parent
API = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices"
CET = ZoneInfo("Europe/Berlin")
XS = (1, 2, 4)
DAYS = 60      # history shown
NORM = 30      # days before the delivery day that form the comparison average
CWE = {"GER": "Germany", "FR": "France", "NL": "Netherlands", "BE": "Belgium", "AT": "Austria"}


def tb(prices, x, per_hour=1):
    """TBx in currency/MW. per_hour = number of products in an hour."""
    s, n = sorted(prices), x * per_hour
    return (sum(s[-n:]) - sum(s[:n])) / per_hour


def tb_ordered(prices, x):
    """Best x-hour spread when every charge hour comes before every discharge hour."""
    return max(sum(sorted(prices[k:])[-x:]) - sum(sorted(prices[:k])[:x])
               for k in range(x, len(prices) - x + 1))


def fetch(day, market, areas, currency):
    """Parsed response, or None if the auction has no result for that day yet."""
    f = HERE / "data" / f"{day}_{market}.json"
    if f.exists():
        return json.loads(f.read_text())
    url = f"{API}?date={day}&market={market}&deliveryArea={areas}&currency={currency}"
    req = urllib.request.Request(url, headers={"User-Agent": "tbx-overview/1.0"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
            break
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 3:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
        time.sleep(2 ** attempt)
    time.sleep(0.2)
    if not body:
        return None
    d = json.loads(body)
    d["final"] = all(s["state"] == "Final" for s in d["areaStates"])
    if d["final"]:
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps(d))
    return d


def series(d, area):
    """[(start, price)] in delivery order; raises if any price is missing."""
    rows = [(datetime.fromisoformat(e["deliveryStart"]), e["entryPerArea"][area])
            for e in d["multiAreaEntries"]]
    return sorted(rows)


def hourly(rows):
    h = {}
    for t, p in rows:
        h.setdefault(t.replace(minute=0), []).append(p)
    return [(t, statistics.fmean(v)) for t, v in sorted(h.items())]


def load(day):
    """All markets for one day in EUR, or None unless both auctions are out."""
    cwe = fetch(day, "DayAhead", ",".join(CWE), "EUR")
    gb = fetch(day, "N2EX_DayAhead", "UK", "GBP")
    if not cwe or not gb:
        return None
    fx = gb["exchangeRate"]  # GBP per EUR
    if not 0.6 < fx < 1.1:
        raise ValueError(f"{day}: implausible GBP per EUR rate {fx}")
    raw = {"GB": [(t, p / fx) for t, p in series(gb, "UK")]}
    raw.update({a: series(cwe, a) for a in CWE})
    out = {"fx": fx, "final": cwe["final"] and gb["final"], "m": {}}
    for a, rows in raw.items():
        h = hourly(rows)
        if not 23 <= len(h) <= 25 or len(rows) % len(h):
            raise ValueError(f"{day} {a}: {len(rows)} prices over {len(h)} hours")
        p = [v for _, v in h]
        out["m"][a] = {
            "hours": [t.astimezone(CET).strftime("%H:%M") for t, _ in h], "p": p,
            "tb": {x: tb(p, x) for x in XS},
            "ordered": {x: tb_ordered(p, x) for x in XS},
            "native": {x: tb([v for _, v in rows], x, len(rows) // len(h)) for x in XS}}
    return out


def build():
    today = datetime.now(CET).date()
    day = today + timedelta(days=1)
    cur = load(day)
    if cur is None:
        day = today
        cur = load(day)
    if cur is None:
        raise SystemExit(f"No complete prices for {today} or the day after")

    def past_day(d):
        try:
            return load(d)
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            return None  # older than the public window

    days = [day - timedelta(days=i) for i in range(1, DAYS)]
    with ThreadPoolExecutor(4) as pool:
        hist = {d: r for d, r in zip(days, pool.map(past_day, days)) if r}
    hh = fetch(day, "GbHalfHour_DayAhead", "UK", "GBP")
    hh_tb = {x: tb([p for _, p in series(hh, "UK")], x, 2) for x in XS} if hh else None

    dates = sorted(hist) + [day]
    norm = [hist[d] for d in sorted(hist) if d >= day - timedelta(days=NORM)]
    if len(norm) < NORM:
        raise SystemExit(f"Only {len(norm)} of the {NORM} comparison days loaded")
    markets = []
    for a, name in {"GB": "Great Britain", **CWE}.items():
        m = cur["m"][a]
        past = {x: [r["m"][a]["tb"][x] for r in norm] for x in XS}
        ends = lambda p, x: (statistics.fmean(sorted(p)[-x:]), statistics.fmean(sorted(p)[:x]))
        parts = {x: [round(v, 1) for v in (*ends(m["p"], x), *map(statistics.fmean, zip(*(ends(r["m"][a]["p"], x) for r in norm))))] for x in XS}
        markets.append({
            "parts": parts, "mean": round(statistics.fmean(m["p"]), 1), "neg": sum(v < 0 for v in m["p"]),
            "meanAvg": round(statistics.fmean(statistics.fmean(r["m"][a]["p"]) for r in norm), 1),
            "name": name, "hours": m["hours"], "p": [round(v, 2) for v in m["p"]],
            **{k: {x: round(m[k][x], 1) for x in XS} for k in ("tb", "ordered", "native")},
            "avg": {x: round(statistics.fmean(past[x]), 1) for x in XS},
            "year": {k: {x: round(365 * v) for x, v in vals.items()} for k, vals in {
                "day": m["tb"],
                "avg": {x: statistics.fmean(past[x]) for x in XS},
                "avgOrdered": {x: statistics.fmean(r["m"][a]["ordered"][x] for r in norm) for x in XS}}.items()},
            "hist": {x: [round((hist[d] if d in hist else cur)["m"][a]["tb"][x], 1) for d in dates] for x in XS}})
    ndays = [d for d in sorted(hist) if d >= day - timedelta(days=NORM)] + [day]
    tb2 = {a: {d: (hist[d] if d in hist else cur)["m"][a]["tb"][2] for d in ndays} for a in ("GB", *CWE)}
    price = {a: {d: statistics.fmean((hist[d] if d in hist else cur)["m"][a]["p"]) for d in ndays} for a in tb2}
    drv = drivers.gather(day, ndays, tb2, CWE, price)
    return {"drivers": drv, "day": str(day), "tomorrow": day > today, "final": cur["final"], "fx": cur["fx"],
            "built": datetime.now(CET).strftime("%d %b %Y, %H:%M CET" if not datetime.now(CET).dst() else "%d %b %Y, %H:%M CEST"),
            "normDays": len(norm), "dates": [str(d) for d in dates],
            "gbp": {"n2ex": {x: round(cur["m"]["GB"]["tb"][x] * cur["fx"], 1) for x in XS},
                    "hh": hh_tb and {x: round(v, 1) for x, v in hh_tb.items()}},
            "markets": markets}


if __name__ == "__main__":
    # hand-checkable cases
    assert tb([10, 20, 30, 40], 1) == 30 and tb([10, 20, 30, 40], 2) == 40
    assert tb([10, 10, 20, 40], 1, 2) == 20
    assert tb_ordered([40, 10, 30, 5], 1) == 20
    facts = HERE / "facts.json"
    if len(sys.argv) > 2:
        data = json.loads(facts.read_text())
        text = Path(sys.argv[2]).read_text().strip()
        if not text:
            raise SystemExit("The report file is empty")
        data["report"] = [p.strip() for p in text.split("\n\n") if p.strip()]
    else:
        data = build()
        facts.write_text(json.dumps(data))
    for m in data["markets"]:  # json turns the TBx keys into strings
        for k in ("tb", "ordered", "native", "avg", "parts"):
            m[k] = {int(x): v for x, v in m[k].items()}
        m["year"] = {k: {int(x): v for x, v in vals.items()} for k, vals in m["year"].items()}
    data["gbp"] = {k: v and {int(x): q for x, q in v.items()} for k, v in data["gbp"].items()}
    page = (HERE / "page.html").read_text().replace("/*DATA*/null", json.dumps(data).replace("<", "\\u003c"))
    Path(sys.argv[1]).write_text(page)
    print(data["day"], "tomorrow" if data["tomorrow"] else "TODAY (tomorrow not published yet)",
          "final" if data["final"] else "PRELIMINARY", "| history days", len(data["dates"]),
          "| GBP per EUR", data["fx"], "| GB half-hourly", "yes" if data["gbp"]["hh"] else "MISSING")
    for m in data["markets"]:
        print(f"{m['name']:14}", " ".join(f"TB{x} {m['tb'][x]:7.1f} (avg {m['avg'][x]:6.1f}, in order {m['ordered'][x]:6.1f}, native {m['native'][x]:6.1f})" for x in XS))
    print("EUR/MW/year (x365):")
    for m in data["markets"]:
        print(f"{m['name']:14}", " ".join(f"TB{x} {m['year']['day'][x]:7} (30-day avg {m['year']['avg'][x]:7}, in order {m['year']['avgOrdered'][x]:7})" for x in XS))
    print("GBP", data["gbp"])
    print("Price level and ends, EUR/MWh (day, then 30-day average):")
    for m in data["markets"]:
        p = m["parts"][2]
        print(f"{m['name']:14} mean {m['mean']:6.1f} ({m['meanAvg']:6.1f})  2 dearest {p[0]:6.1f} ({p[2]:6.1f})  2 cheapest {p[1]:6.1f} ({p[3]:6.1f})  negative hours {m['neg']}")
    print("Drivers (day | average of comparison days | r with that market's TB2 over those days):")
    for r in data["drivers"]["rows"]:
        print(f"{r['group']:14} {r['name']:38} {r['day']:8} | {r['avg']} | r {r['r']} | n {r['n']} {r['unit']} {r['note']}")
    for x in data["drivers"]["missing"]:
        print("MISSING", x)
    print("report:", "included" if data.get("report") else "none")
