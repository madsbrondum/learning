"""Build the revenue stack for one asset over one window."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

import pandas as pd

from . import calc, elexon, neso
from .calc import Window
from .http import Client

UTC = timezone.utc

# Rough one-sided utilisation (share of contracted MW delivered on average) from each
# service's delivery curve and typical GB frequency. Assumptions, not measurements.
DEFAULT_UTIL = {"DCL": 0.003, "DCH": 0.003, "DML": 0.01, "DMH": 0.01, "DRL": 0.10, "DRH": 0.10}
UTIL_LOW, UTIL_HIGH = 0.5, 1.5  # multipliers on the central utilisation
RTE_SPREAD = 0.05  # +/- on round-trip efficiency for the energy-balance range


@dataclass
class Asset:
    bmu: str
    auction_unit: str
    mw: float
    mwh: float
    name: str = ""
    cm_gbp_per_mw_year: float = 0.0

    def __post_init__(self):
        self.name = self.name or self.bmu
        if self.mw <= 0 or self.mwh <= 0:
            raise ValueError("mw and mwh must be positive")


@dataclass
class Options:
    price_ref: str = "mid"  # mid | system
    imbalance_method: str = "auto"  # auto | metered | util | balance | none
    rte: float = 0.85
    util: dict = field(default_factory=lambda: dict(DEFAULT_UTIL))
    imbalance_used: str = ""  # set by estimate(): what `auto` resolved to


@dataclass
class Stream:
    key: str
    label: str
    kind: str  # observed | modelled | input
    gbp: float
    days: float
    start: datetime | None = None
    end: datetime | None = None
    low: float | None = None  # GBP, modelled streams only
    high: float | None = None
    note: str = ""


@dataclass
class Result:
    asset: Asset
    window: Window
    options: Options
    streams: list[Stream]
    daily: pd.DataFrame
    notes: list[str]
    requests: list[dict]
    run_at: datetime

    def per_mw(self, s: Stream) -> float:
        return s.gbp / self.asset.mw

    def annual(self, s: Stream, value: float | None = None) -> float | None:
        if s.kind == "input":
            return self.asset.cm_gbp_per_mw_year
        return calc.annualise(s.gbp if value is None else value, self.asset.mw, s.days)

    def total(self, kinds: tuple[str, ...]) -> tuple[float, float]:
        """(GBP, GBP/MW/year) summed over streams of the given kinds.

        Each stream is annualised on its own days covered, then the annual figures are
        added. Streams with no coverage contribute nothing.
        """
        ss = [s for s in self.streams if s.kind in kinds]
        return sum(s.gbp for s in ss), sum(self.annual(s) or 0.0 for s in ss)


def _daily(series_by_key: dict[str, pd.Series]) -> pd.DataFrame:
    parts = {}
    for k, v in series_by_key.items():
        v = v.copy()
        v.index = [str(i)[:10] for i in v.index]
        parts[k] = v
    df = pd.DataFrame(parts).sort_index()
    # a blank metered imbalance means "no metered data yet", which is not the same as zero
    fill = [c for c in df.columns if c != "imbalance_metered"]
    df[fill] = df[fill].fillna(0.0)
    df.index.name = "date"
    return df


def estimate(asset: Asset, window: Window, client: Client, opts: Options | None = None) -> Result:
    opts = replace(opts) if opts else Options()
    notes: list[str] = []
    streams: list[Stream] = []
    daily: dict[str, pd.Series] = {}
    first_log = len(client.log)

    # --- identity check ---------------------------------------------------------------
    info = elexon.bmu_info(client, asset.bmu)
    ngc, bmu_type = info if info else (None, None)
    if ngc is None:
        notes.append(f"WARNING: BMU `{asset.bmu}` is not in the Elexon reference list.")
    elif ngc != asset.auction_unit:
        notes.append(
            f"WARNING: Elexon lists the NGC name of `{asset.bmu}` as `{ngc}`, but the auction unit "
            f"given is `{asset.auction_unit}`. The Elexon and NESO figures may be for different units."
        )
    else:
        notes.append(f"Elexon reference list confirms `{asset.bmu}` = NGC name `{asset.auction_unit}` (BMU type {bmu_type}).")

    # --- 1. response and reserve (NESO, exact) -------------------------------------------
    rows = calc.auction_revenue(neso.unit_results(client, asset.auction_unit, window))
    published = neso.published_until(client, window)
    resp_end = min(published.get("Response", window.efa_start), window.efa_end)
    reserve_ends = [v for k, v in published.items() if k != "Response"]
    reserve_end = min(max(reserve_ends), window.efa_end) if reserve_ends else window.efa_start
    rows["date"] = calc.efa_date(rows["deliveryStart"]) if len(rows) else []
    response = rows[rows["serviceType"] == "Response"]
    reserve = rows[rows["serviceType"] != "Response"]

    resp_days = calc.days_between(window.efa_start, resp_end)
    for prod in calc.RESPONSE_PRODUCTS:
        r = response[response["auctionProduct"] == prod]
        if r.empty:
            continue
        key = f"response_{prod}"
        streams.append(
            Stream(key, f"Response {prod}", "observed", float(r["revenue"].sum()), resp_days, window.efa_start, resp_end,
                   note=f"{len(r)} rows, {r['executedQuantity'].sum():g} MW-blocks")
        )
        daily[key] = r.groupby("date")["revenue"].sum()
    if response.empty:
        streams.append(Stream("response", "Frequency response", "observed", 0.0, resp_days, window.efa_start, resp_end,
                              note="no accepted volume"))
    odd = response[response["hours"] != 4]
    if len(odd):
        notes.append(f"{len(odd)} response rows are not 4 hours long (clock change); row durations were used.")

    res_days = calc.days_between(window.efa_start, reserve_end)
    if reserve.empty:
        streams.append(Stream("reserve", "Reserve (BR/QR/SR)", "observed", 0.0, res_days, window.efa_start, reserve_end,
                              note="no accepted volume"))
    for svc, r in reserve.groupby("serviceType"):
        key = "reserve_" + svc.lower().replace(" ", "_")
        streams.append(
            Stream(key, svc, "observed", float(r["revenue"].sum()), res_days, window.efa_start, reserve_end,
                   note=f"{len(r)} rows; products {', '.join(sorted(r['auctionProduct'].unique()))}")
        )
        daily[key] = r.groupby("date")["revenue"].sum()

    # --- prices and Elexon coverage ------------------------------------------------------
    # one extra day at the front: the EFA window opens at 23:00 the evening before
    sysp_ext = elexon.system_prices(client, Window(window.label, window.first_day - timedelta(days=1), window.last_day))
    sysp = sysp_ext[sysp_ext["start"] >= window.start].reset_index(drop=True)
    if sysp.empty:
        elx_end = window.start
    else:
        elx_end = min(sysp["start"].max().to_pydatetime() + timedelta(minutes=30), window.end)
    elx_days = calc.days_between(window.start, elx_end)
    keys = ["settlementDate", "settlementPeriod"]

    # --- 2. balancing mechanism ----------------------------------------------------------
    acc = elexon.acceptances(client, asset.bmu, window)
    n_acc = int(acc["acceptanceNumber"].nunique()) if len(acc) else 0
    bm_gbp, bm_note = 0.0, "0 acceptances"
    bm_vol = pd.DataFrame(columns=keys + ["bm_mwh"])
    if n_acc:
        dates = sorted({pd.Timestamp(d).date() for d in acc["settlementDate"]})
        cf = elexon.bm_cashflows(client, asset.bmu, dates)
        bm_gbp = float(cf["cashflow"].sum())
        off, bid = cf[cf["side"] == "offer"], cf[cf["side"] == "bid"]
        bm_note = (
            f"{n_acc} acceptances; offers {off['volume'].sum():.1f} MWh / GBP {off['cashflow'].sum():,.0f}; "
            f"bids {bid['volume'].sum():.1f} MWh / GBP {bid['cashflow'].sum():,.0f}"
        )
        daily["bm"] = cf.groupby("settlementDate")["cashflow"].sum()
        bm_vol = cf.groupby(keys, as_index=False)["volume"].sum().rename(columns={"volume": "bm_mwh"})
        if cf.empty:
            notes.append("Acceptances exist but Elexon has not published indicative cashflows for them yet.")
    streams.append(Stream("bm", "Balancing Mechanism", "observed", bm_gbp, elx_days, window.start, elx_end, note=bm_note))

    # --- 3. wholesale: PN energy x reference price -----------------------------------------
    pn = calc.pn_energy_by_period(elexon.physical_notifications(client, asset.bmu, window))
    pn = pn.merge(sysp[keys + ["price"]].rename(columns={"price": "system_price"}), on=keys, how="inner")
    if opts.price_ref == "mid":
        mid = elexon.market_index(client, window)
        pn = pn.merge(mid[keys + ["price"]].rename(columns={"price": "mid_price"}), on=keys, how="left")
        missing = int(pn["mid_price"].isna().sum())
        if missing:
            notes.append(f"{missing} settlement periods with PN had no Market Index price; system price used for those.")
        pn["ref_price"] = pn["mid_price"].fillna(pn["system_price"])
        ref_name = "Elexon Market Index Data (volume-weighted)"
    elif opts.price_ref == "system":
        pn["ref_price"] = pn["system_price"]
        ref_name = "Elexon system (imbalance) price"
    else:
        raise ValueError(f"unknown price reference {opts.price_ref!r}")
    pn["wholesale"] = pn["net_mwh"] * pn["ref_price"]
    exp, imp = pn["export_mwh"].sum(), pn["import_mwh"].sum()
    streams.append(
        Stream("wholesale", "Wholesale (PN x price)", "observed", float(pn["wholesale"].sum()), elx_days, window.start, elx_end,
               note=f"{ref_name}; PN export {exp:,.0f} MWh, import {imp:,.0f} MWh")
    )
    daily["wholesale"] = pn.groupby("settlementDate")["wholesale"].sum()
    if imp > 0 and elx_days > 0:
        notes.append(
            f"PN throughput: {exp / asset.mwh / elx_days:.2f} export cycles/day; export/import ratio {exp / imp:.2f} "
            f"(a ratio far from the round-trip efficiency means energy moved outside the PN)."
        )

    # --- 4. imbalance / response energy ----------------------------------------------------
    # Secondary (type V) BM Units get no ABSVD adjustment for response energy, so it is
    # settled as imbalance. For primary BM Units ABSVD removes it from imbalance.
    method = opts.imbalance_method
    metered = pd.DataFrame()
    if method in ("auto", "metered"):
        metered = elexon.metered_volumes(client, asset.bmu, window)
    if method == "auto":
        if bmu_type != "V":
            method = "none"
            notes.append(
                f"Imbalance not estimated: `{asset.bmu}` is BMU type {bmu_type}, not a secondary (V) unit, so ABSVD takes "
                f"response energy out of its imbalance. Force a method with `--imbalance-method` if you disagree."
            )
        elif metered.empty:
            method = "util"
            notes.append("No metered volumes (B1610) published for this window yet; response energy modelled with `util`.")
        else:
            method = "metered"
    opts.imbalance_used = method

    if method == "metered":
        m = metered.merge(sysp[keys + ["start", "price"]], on=keys, how="inner")
        m = m.merge(pn[keys + ["net_mwh"]], on=keys, how="left").merge(bm_vol, on=keys, how="left").fillna({"net_mwh": 0.0, "bm_mwh": 0.0})
        m["bm_mwh"] = m["bm_mwh"].astype(float)
        m["imb_mwh"] = m["metered_mwh"] - m["net_mwh"] - m["bm_mwh"]
        m["value"] = m["imb_mwh"] * m["price"]
        n_days = m["settlementDate"].nunique()
        runs = ", ".join(f"{k} {v}" for k, v in m["run"].value_counts().items())
        streams.append(
            Stream("imbalance", "Imbalance (metered - PN - BM)", "observed", float(m["value"].sum()), len(m) / 48.0,
                   m["start"].min().to_pydatetime() if len(m) else None,
                   (m["start"].max() + pd.Timedelta(minutes=30)).to_pydatetime() if len(m) else None,
                   note=f"{n_days} settlement days with metered data (runs: {runs}); metered export {m['metered_mwh'].clip(lower=0).sum():,.0f} MWh, "
                        f"import {abs(m['metered_mwh'].clip(upper=0).sum()):,.0f} MWh; net imbalance {m['imb_mwh'].sum():+,.0f} MWh")
        )
        daily["imbalance_metered"] = m.groupby("settlementDate")["value"].sum()
        if bmu_type != "V":
            notes.append("Metered imbalance on a primary BM Unit still contains response energy that ABSVD would remove; it overstates imbalance.")
        if len(m) / 48.0 < elx_days - 0.5:
            notes.append(
                f"Metered volumes cover {len(m) / 48.0:.1f} of the {elx_days:.1f} days that prices cover; Elexon publishes them about "
                f"a week after delivery. The imbalance line is annualised on its own days."
            )
    elif method == "util":
        contracted = calc.contracted_mw_by_half_hour(response)
        energy = calc.response_energy_from_utilisation(contracted, opts.util)
        price = sysp_ext.set_index("start")["price"]
        val = (energy * price.reindex(energy.index)).dropna()
        central = float(val.sum())
        lo, hi = sorted((central * UTIL_LOW, central * UTIL_HIGH))
        end = min(resp_end, elx_end)
        e = energy.reindex(val.index)
        used = ", ".join(f"{p} {opts.util.get(p, 0):g}" for p in calc.RESPONSE_PRODUCTS if (response["auctionProduct"] == p).any())
        streams.append(
            Stream("imbalance", "Response energy at system price", "modelled", central,
                   calc.days_between(window.efa_start, end), window.efa_start, end, lo, hi,
                   note=f"utilisation {used or 'n/a'}; net {e.sum():+,.1f} MWh (export {e.clip(lower=0).sum():,.1f}, import {abs(e.clip(upper=0).sum()):,.1f})")
        )
        if len(val):
            d = calc.efa_date(val.index.to_series())
            daily["imbalance_modelled"] = val.groupby(d).sum()
    elif method == "balance":
        scen = {}
        for rte in (opts.rte, opts.rte - RTE_SPREAD, min(opts.rte + RTE_SPREAD, 1.0)):
            for soc0 in (0.5, 0.0, 1.0):
                e = calc.response_energy_from_balance(pn, asset.mwh, rte, soc0)
                scen[(rte, soc0)] = (e, float((e.values * pn["system_price"].values).sum()))
        e, central = scen[(opts.rte, 0.5)]
        vals = [v for _, v in scen.values()]
        streams.append(
            Stream("imbalance", "Response energy at system price", "modelled", central, elx_days, window.start, elx_end,
                   min(vals), max(vals),
                   note=f"energy balance, RTE {opts.rte:g} +/- {RTE_SPREAD:g}, start SoC 0-100%; net {e.sum():+,.1f} MWh outside PN")
        )
        daily["imbalance_modelled"] = pd.Series(e.values * pn["system_price"].values).groupby(pn["settlementDate"].values).sum()
    elif method != "none":
        raise ValueError(f"unknown imbalance method {method!r}")

    # --- capacity market (input) ---------------------------------------------------------
    if asset.cm_gbp_per_mw_year:
        streams.append(
            Stream("capacity_market", "Capacity Market", "input",
                   asset.cm_gbp_per_mw_year * asset.mw * window.days / 365.0, window.days, window.start, window.end,
                   note="user input, pro-rated over the full window; not from data")
        )

    return Result(asset, window, opts, streams, _daily(daily), notes, client.log[first_log:], datetime.now(UTC))
