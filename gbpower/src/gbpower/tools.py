"""Expose the fetchers as agent tools.

``TOOLS`` holds tool definitions in the Anthropic Messages API format
(``name`` / ``description`` / ``input_schema``); ``call_tool(name, args)`` runs one
and returns a JSON string small enough to hand back to a model.
"""

from __future__ import annotations

import json
from typing import Any, Callable

import pandas as pd

from . import elexon, neso, nordpool

MAX_ROWS = 300  # rows returned to the model; the rest is summarised

_DATE = {"type": "string", "description": "ISO date, YYYY-MM-DD"}
_TS = {
    "type": "string",
    "description": "ISO timestamp in UTC (e.g. 2026-12-01T00:00Z) or a date (= midnight UTC)",
}


def _spec(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {
        "name": name,
        "description": description,
        "input_schema": {"type": "object", "properties": props, "required": required},
    }


_REGISTRY: dict[str, tuple[dict, Callable[..., pd.DataFrame]]] = {
    "get_day_ahead_prices": (
        _spec(
            "get_day_ahead_prices",
            "GB hourly day-ahead auction prices (N2EX, Nord Pool) in GBP/MWh for delivery dates "
            "(CET days) start_date..end_date inclusive.",
            {"start_date": _DATE, "end_date": _DATE},
            ["start_date", "end_date"],
        ),
        nordpool.day_ahead_prices,
    ),
    "get_imbalance_prices": (
        _spec(
            "get_imbalance_prices",
            "GB system imbalance prices (system sell/buy price, GBP/MWh) and net imbalance volume "
            "(MWh, positive = system short) per half-hourly settlement period, for settlement "
            "dates start_date..end_date inclusive.",
            {"start_date": _DATE, "end_date": _DATE},
            ["start_date", "end_date"],
        ),
        elexon.imbalance_prices,
    ),
    "get_net_imbalance_volume": (
        _spec(
            "get_net_imbalance_volume",
            "Outturn GB net imbalance volume (NIV, MWh; positive = system short) per settlement "
            "period for settlement dates start_date..end_date inclusive.",
            {"start_date": _DATE, "end_date": _DATE},
            ["start_date", "end_date"],
        ),
        elexon.net_imbalance_volume,
    ),
    "get_indicated_imbalance_forecast": (
        _spec(
            "get_indicated_imbalance_forecast",
            "NESO's latest day-ahead forecast of indicated imbalance, generation, demand and margin "
            "(MW) per settlement period. National boundary 'N' by default.",
            {"boundary": {"type": "string", "description": "N (national) or B1..B10", "default": "N"}},
            [],
        ),
        elexon.indicated_imbalance,
    ),
    "get_market_index_prices": (
        _spec(
            "get_market_index_prices",
            "Half-hourly Market Index Data: volume-weighted average price (GBP/MWh) and volume (MWh) "
            "of short-term GB power trades (EPEX, provider APXMIDP). This is the market VWAP used "
            "as the reference price in imbalance pricing.",
            {"start": _TS, "end": _TS},
            ["start", "end"],
        ),
        elexon.market_index_prices,
    ),
    "get_daily_vwap": (
        _spec(
            "get_daily_vwap",
            "Volume-weighted average price per UK-local day (GBP/MWh) built from Market Index Data.",
            {"start": _TS, "end": _TS},
            ["start", "end"],
        ),
        lambda start, end: elexon.vwap(elexon.market_index_prices(start, end)).reset_index(),
    ),
    "get_bm_activations": (
        _spec(
            "get_bm_activations",
            "Balancing Mechanism acceptances (BOALF): each instruction NESO issued to a BM unit, with "
            "time window, MW levels and flags (soFlag, storFlag, rrFlag). No prices. Optionally "
            "filter to specific BM units (e.g. T_DRAXX-1).",
            {
                "start": _TS,
                "end": _TS,
                "bm_units": {"type": "array", "items": {"type": "string"}},
            },
            ["start", "end"],
        ),
        elexon.bm_activations,
    ),
    "get_bm_accepted_stack": (
        _spec(
            "get_bm_accepted_stack",
            "Priced Balancing Mechanism volumes for one settlement date: accepted bids/offers with "
            "original and final prices (GBP/MWh) and volumes (MWh) as used in the imbalance price "
            "calculation. Pass periods (1-50) to limit API calls.",
            {
                "settlement_date": _DATE,
                "periods": {"type": "array", "items": {"type": "integer"}},
                "side": {"type": "string", "enum": ["offer", "bid", "both"], "default": "both"},
            },
            ["settlement_date"],
        ),
        elexon.bm_accepted_stack,
    ),
    "get_balancing_services_adjustments": (
        _spec(
            "get_balancing_services_adjustments",
            "DISBSAD: cost (GBP), volume (MWh) and implied price of NESO balancing actions taken "
            "outside the Balancing Mechanism (trades, reserve utilisation) per settlement period.",
            {"start": _TS, "end": _TS},
            ["start", "end"],
        ),
        elexon.balancing_services_adjustments,
    ),
    "get_ancillary_auction_results": (
        _spec(
            "get_ancillary_auction_results",
            "Clearing prices (GBP/MW/h) and cleared volumes (MW) from NESO's daily response and "
            "reserve auctions: Dynamic Containment (DCL/DCH), Moderation (DML/DMH), Regulation "
            "(DRL/DRH), Balancing Reserve (PBR/NBR), Quick Reserve (PQR/NQR), Slow Reserve "
            "(PSR/NSR). Delivery dates inclusive.",
            {
                "start_date": _DATE,
                "end_date": _DATE,
                "products": {"type": "array", "items": {"type": "string", "enum": list(neso.ANCILLARY_PRODUCTS)}},
            },
            ["start_date", "end_date"],
        ),
        neso.ancillary_auction_results,
    ),
    "get_capacity_market_clearing_prices": (
        _spec(
            "get_capacity_market_clearing_prices",
            "GB Capacity Market auction clearing prices (GBP/kW/year) with target and awarded "
            "capacity (MW), for T-4 and T-1 auctions.",
            {"auction": {"type": "string", "enum": ["T-4", "T-1", "all"], "default": "all"}},
            [],
        ),
        neso.capacity_market_clearing_prices,
    ),
}

TOOLS: list[dict] = [spec for spec, _ in _REGISTRY.values()]


def fetch(name: str, args: dict[str, Any] | None = None) -> pd.DataFrame:
    """Run a tool and return the full DataFrame (for Python callers)."""
    if name not in _REGISTRY:
        raise KeyError(f"unknown tool {name!r}; choose from {sorted(_REGISTRY)}")
    return _REGISTRY[name][1](**(args or {}))


def to_payload(df: pd.DataFrame, max_rows: int = MAX_ROWS) -> dict:
    """Compact JSON-safe dict for a model: column names once, rows as arrays, floats
    rounded, constant columns moved to ``constant``, plus mean/min/max per numeric column.
    """
    out: dict[str, Any] = {"row_count": len(df)}
    if df.empty:
        out["columns"], out["rows"] = list(map(str, df.columns)), []
        return out
    df = df.reset_index(drop=True)
    for c in df.select_dtypes("datetimetz").columns:
        df[c] = df[c].dt.strftime("%Y-%m-%dT%H:%MZ")
    num = df.select_dtypes("number")
    if not num.empty and len(df) > 1:
        out["summary"] = json.loads(num.describe().loc[["mean", "min", "max"]].round(3).to_json())
    if len(df) > 1:
        const = [c for c in df.columns if df[c].nunique(dropna=False) == 1]
        if const:
            out["constant"] = json.loads(df.loc[0, const].to_json())
            df = df.drop(columns=const)
    shown = df.head(max_rows).round(3)
    split = json.loads(shown.to_json(orient="split", index=False, date_format="iso"))
    out["columns"], out["rows"] = split["columns"], split["data"]
    if len(df) > max_rows:
        out["truncated"] = f"showing first {max_rows} of {len(df)} rows; narrow the query for more"
    return out


def call_tool(name: str, args: dict[str, Any] | None = None, max_rows: int = MAX_ROWS) -> str:
    """Run a tool for an agent. Errors are returned as JSON rather than raised."""
    try:
        return json.dumps(to_payload(fetch(name, args), max_rows))
    except Exception as e:  # surface to the model so it can retry with other args
        return json.dumps({"error": f"{type(e).__name__}: {e}"})
