"""Fetch GB wind, solar and temperature from Open-Meteo as one hourly UTC table.

    python weather/fetch_weather.py forecast --days 7
    python weather/fetch_weather.py previous --start 2025-01-01 --end 2025-03-31
    python weather/fetch_weather.py era5     --start 2025-01-01 --end 2025-03-31

Train price models on `previous`, not `era5`: ERA5 is what the weather turned out
to be, which nobody knew at auction time.

`previous` defaults to --lead-days 2. Lead N means "issued about N x 24h before each
valid hour", so lead 1 for 18:00 tomorrow is issued 18:00 today, after the morning
day-ahead auction. Lead 2 is always issued before it.

Wind and temperature are values at the timestamp; radiation is the mean over the
preceding hour. Data: Open-Meteo.com (CC BY 4.0), free tier is non-commercial.
"""

import argparse
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

URLS = {
    "forecast": "https://api.open-meteo.com/v1/forecast",
    "previous": "https://previous-runs-api.open-meteo.com/v1/forecast",
    "era5": "https://archive-api.open-meteo.com/v1/archive",
}

# Pinned, rather than Open-Meteo's "best_match", so that the model behind the
# numbers does not change between training and live use.
DEFAULT_MODEL = "gfs_global"

# Approximate (latitude, longitude): wind near large farms, solar where capacity is
# concentrated, temperature at population centres.
SITES = {
    "wind_speed_100m": {
        "hornsea": (53.9, 1.8),
        "dogger_bank": (54.8, 1.9),
        "east_anglia": (52.2, 2.5),
        "seagreen": (56.6, -1.8),
        "moray_firth": (58.1, -2.8),
        "irish_sea": (54.05, -3.5),
        "whitelee": (55.7, -4.3),
    },
    "shortwave_radiation": {
        "cambridgeshire": (52.4, 0.0),
        "wiltshire": (51.35, -2.0),
        "cornwall": (50.4, -4.8),
        "kent": (51.2, 0.8),
    },
    "temperature_2m": {
        "london": (51.5, -0.1),
        "birmingham": (52.5, -1.9),
        "manchester": (53.5, -2.2),
        "leeds": (53.8, -1.5),
        "glasgow": (55.9, -4.3),
        "cardiff": (51.5, -3.2),
    },
}

CHUNK_DAYS = 90


class WeatherError(RuntimeError):
    pass


def get_json(url, params, attempts=4):
    """GET with retries for brief failures. Hourly and daily quotas fail at once."""
    for attempt in range(1, attempts + 1):
        try:
            r = requests.get(url, params=params, timeout=60)
        except (requests.ConnectionError, requests.Timeout) as e:
            problem, wait = str(e), 2**attempt
        else:
            if r.ok:
                return r.json()
            try:
                reason = r.json()["reason"]
            except (ValueError, KeyError, TypeError):
                reason = r.text[:200]
            problem = f"HTTP {r.status_code}: {reason}"
            if r.status_code == 429 and "minutely" in reason.lower():
                wait = 61
            elif r.status_code >= 500:
                wait = 2**attempt
            else:
                raise WeatherError(problem)
        if attempt < attempts:
            time.sleep(wait)
    raise WeatherError(f"gave up after {attempts} attempts: {problem}")


def date_chunks(start, end, days=CHUNK_DAYS):
    while start <= end:
        stop = min(start + timedelta(days=days - 1), end)
        yield start, stop
        start = stop + timedelta(days=1)


def fetch_variable(mode, variable, extra, model, lead_days):
    """One variable at all of its sites, as columns named <variable>_<site>."""
    sites = SITES[variable]
    api_name = f"{variable}_previous_day{lead_days}" if mode == "previous" else variable
    payload = get_json(
        URLS[mode],
        {
            "latitude": ",".join(str(lat) for lat, _ in sites.values()),
            "longitude": ",".join(str(lon) for _, lon in sites.values()),
            "hourly": api_name,
            "models": "era5" if mode == "era5" else model,
            "wind_speed_unit": "ms",
            "timezone": "GMT",
            # The default prefers land cells, which is wrong for offshore wind.
            "cell_selection": "nearest" if variable == "wind_speed_100m" else "land",
            **extra,
        },
    )
    results = payload if isinstance(payload, list) else [payload]
    if len(results) != len(sites):
        raise WeatherError(f"asked for {len(sites)} sites, got {len(results)}")
    return pd.DataFrame(
        {
            f"{variable}_{site}": pd.Series(
                res["hourly"][api_name],
                index=pd.to_datetime(res["hourly"]["time"], utc=True),
                dtype="float64",
            )
            for site, res in zip(sites, results)
        }
    )


def fetch(mode, start=None, end=None, days=7, model=DEFAULT_MODEL, lead_days=2):
    """Hourly table indexed by time_utc. Dates are inclusive UTC days."""
    if mode == "forecast":
        periods = [{"forecast_days": days}]
    else:
        if start is None or end is None or start > end:
            raise ValueError("need start and end, with start <= end")
        periods = [
            {"start_date": a.isoformat(), "end_date": b.isoformat()}
            for a, b in date_chunks(start, end)
        ]
    df = pd.concat(
        pd.concat(
            [fetch_variable(mode, v, p, model, lead_days) for v in SITES], axis=1
        )
        for p in periods
    ).rename_axis("time_utc")

    # Open-Meteo answers 200 with nulls when a model lacks a variable or period.
    empty = [c for c in df if df[c].isna().all()]
    if empty:
        raise WeatherError(f"no data at all for: {', '.join(empty)}")
    missing = df.isna().sum()
    for column, n in missing[missing > 0].items():
        print(f"warning: {column}: {n} of {len(df)} hours missing", file=sys.stderr)
    return df


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="mode", required=True)
    for mode in URLS:
        s = sub.add_parser(mode)
        s.add_argument("--out", type=Path, help="CSV path (default: data/weather_*.csv)")
        if mode == "forecast":
            s.add_argument("--days", type=int, default=7, choices=range(1, 17))
        else:
            s.add_argument("--start", type=date.fromisoformat, required=True)
            s.add_argument("--end", type=date.fromisoformat, required=True)
        if mode != "era5":
            s.add_argument("--model", default=DEFAULT_MODEL)
        if mode == "previous":
            s.add_argument("--lead-days", type=int, default=2, choices=range(1, 8))
    args = vars(p.parse_args())
    out = args.pop("out")
    try:
        df = fetch(**args)
    except (WeatherError, ValueError) as e:
        sys.exit(f"error: {e}")
    if out is None:
        tag = f"_{args['model']}" if "model" in args else ""
        tag += f"_lead{args['lead_days']}" if "lead_days" in args else ""
        span = f"{df.index[0]:%Y%m%d}-{df.index[-1]:%Y%m%d}"
        root = Path(__file__).resolve().parent.parent
        out = root / "data" / f"weather_{args['mode']}{tag}_{span}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out)
    print(f"{len(df)} hours x {df.shape[1]} columns -> {out}")


if __name__ == "__main__":
    main()
