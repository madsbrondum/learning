"""Render results: terminal table, daily CSV, markdown report, leaderboard."""

from __future__ import annotations

from pathlib import Path

from .model import DEFAULT_UTIL, RTE_SPREAD, UTIL_HIGH, UTIL_LOW, Result

KIND = {"observed": "data", "modelled": "MODELLED", "input": "input"}


def _money(x: float | None) -> str:
    return "n/a" if x is None else f"{x:,.0f}"


def _t(dt) -> str:
    return "n/a" if dt is None else dt.strftime("%Y-%m-%d %H:%M")


def _md(headers: list[str], rows: list[list[str]], right: set[int] = frozenset()) -> str:
    rows = [[str(c) for c in r] for r in rows]
    w = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    fmt = lambda r: "| " + " | ".join(c.rjust(w[i]) if i in right else c.ljust(w[i]) for i, c in enumerate(r)) + " |"
    sep = "|" + "|".join("-" * (w[i] + 1) + (":" if i in right else "-") for i in range(len(headers))) + "|"
    return "\n".join([fmt(headers), sep] + [fmt(r) for r in rows])


def stack_table(res: Result) -> str:
    rows = []
    for s in res.streams:
        rows.append([s.label, KIND[s.kind], _money(s.gbp), _money(res.per_mw(s)), _money(res.annual(s)), f"{s.days:.2f}"])
    obs = res.total(("observed",))
    rows.append(["**Total from data**", "", _money(obs[0]), _money(obs[0] / res.asset.mw), _money(obs[1]), ""])
    if any(s.kind != "observed" for s in res.streams):
        allk = res.total(("observed", "modelled", "input"))
        rows.append(["**Total incl. modelled/input**", "", _money(allk[0]), _money(allk[0] / res.asset.mw), _money(allk[1]), ""])
    return _md(["Stream", "Basis", "GBP", "GBP/MW", "GBP/MW/year", "Days"], rows, right={2, 3, 4, 5})


def _coverage(res: Result) -> str:
    rows = [[s.label, _t(s.start), _t(s.end), f"{s.days:.2f}", s.note] for s in res.streams]
    return _md(["Stream", "From (UTC)", "To (UTC)", "Days", "Detail"], rows, right={3})


def _assumptions(res: Result) -> list[str]:
    o, a, w = res.options, res.asset, res.window
    out = [
        f"Asset size is as given: {a.mw:g} MW / {a.mwh:g} MWh. All GBP/MW figures divide by {a.mw:g} MW.",
        "Annualised = GBP / MW x 365 / days covered, per stream. Streams can cover different numbers of days "
        "(auction results are published a day ahead; settlement data lags), so the annual total is the sum of "
        "per-stream annual figures and the GBP total mixes windows.",
        "Elexon streams use settlement days (00:00-24:00 UK time); NESO streams use EFA days (23:00-23:00 UK time).",
        "Response and reserve: executedQuantity x clearingPrice x row duration. Availability payments only; no "
        "performance penalties or non-delivery deductions.",
        "Balancing Mechanism: Elexon indicative cashflows (EBOCF), i.e. accepted volume x bid/offer price per "
        "settlement period. Indicative, before settlement reruns.",
        "Wholesale: PN energy per settlement period (trapezoid integration) x the reference price. Export is revenue, "
        "import is cost. The PN is a plan, not metered output, and the real contract prices are unknown. No losses, "
        "network charges, supplier levies or trading fees.",
        f"Wholesale reference price: `{o.price_ref}` "
        + ("(Elexon Market Index Data, volume-weighted across providers; a short-term intraday index, not the day-ahead auction)."
           if o.price_ref == "mid" else "(Elexon system/imbalance price)."),
    ]
    used = o.imbalance_used or o.imbalance_method
    if used == "metered":
        out.append(
            "Imbalance (data, method `metered`): (metered volume - PN volume - BM accepted volume) x system price per "
            "settlement period, with metered volume from Elexon B1610 (latest settlement run). This is Modo's formula for "
            "Virtual Lead Party (secondary) BM Units, where response energy is not removed by ABSVD and so is settled as "
            "imbalance. Only days with published metered data are counted."
        )
    elif used == "util":
        util = ", ".join(f"{k} {v:g}" for k, v in o.util.items())
        dflt = "defaults" if o.util == DEFAULT_UTIL else "user-set"
        out.append(
            f"Response energy (MODELLED, method `util`): each half hour, low services export and high services import "
            f"contracted MW x utilisation x 0.5 h, valued at the system price. Utilisation ({dflt}): {util}. "
            f"Range = {UTIL_LOW:g}x to {UTIL_HIGH:g}x the central utilisation. Utilisation is flat in time, so the link "
            f"between frequency and system price is ignored."
        )
    elif used == "balance":
        out.append(
            f"Response energy (MODELLED, method `balance`): state of charge is walked through the PN with round-trip "
            f"efficiency {o.rte:g}; whatever would push it outside 0-{a.mwh:g} MWh is taken as energy exchanged outside "
            f"the PN and valued at the system price in that period. Range = RTE +/- {RTE_SPREAD:g} and start SoC 0-100%. "
            f"Timing of that energy is a guess."
        )
    else:
        out.append("Imbalance / response energy: not estimated.")
    if used in ("util", "balance"):
        out.append(
            "The modelled line only applies where response energy is settled as imbalance: secondary (V__) BM Units and "
            "non-BM units. For primary BM Units ABSVD removes it. Read the two totals separately."
        )
    out.append(
        "Capacity Market: " + (f"user input of GBP {a.cm_gbp_per_mw_year:,.0f}/MW/year, reported separately."
                               if a.cm_gbp_per_mw_year else "not included (no `--cm-gbp-per-mw-year` given).")
    )
    out.append("Not covered: any other contract (tolls, floors, DNO services, embedded benefits), and all costs.")
    return out


MODO_NOTE = """\
Read from https://modoenergy.com/methodology/gb (page dated 15 December 2026) on 2026-12-23.

- **Response and reserve**: same as Modo. Accepted MW x clearing price from NESO auction results,
  no performance penalties. Reserve utilisation sits in the BM line in both.
- **Wholesale**: Modo also treats the whole PN as contracted volume, but prices hourly-shaped PN
  at the average of the N2EX and EPEX day-ahead hourly auctions and half-hourly-shaped PN at the
  EPEX continuous RPD HH index. Those prices are licensed. This tool prices all PN volume at one
  series: Elexon Market Index Data (`mid`, built from short-term exchange trades, so closest to
  the intraday index) or the system price. Expect the wholesale line to differ most on days when
  day-ahead and intraday prices diverge.
- **Balancing Mechanism**: Modo computes cashflows from bid-offer acceptances under BSC Section T
  using Elexon's revised ISPSTACK publication. This tool sums Elexon's indicative period cashflows
  (EBOCF). Same quantity, possibly a different revision.
- **Imbalance**: Modo uses (metered - PN - ABSVD) x system price, and for Virtual Lead Party
  (secondary) BM Units (metered - PN - BM volume) x system price, because response volumes are
  not removed for those. The `metered` method here is that second formula. For primary BM Units
  this tool does not estimate imbalance, because the ABSVD volume is not published per unit.
  For units without metered data Modo models response energy from 1 Hz frequency data with 85%
  import and 99% export efficiency; the `util` method here is a much cruder stand-in.
- **Capacity Market**: Modo derives it from the CM register with monthly weighting factors and
  CPI indexation. Here it is a flat user input.
- **Asset size**: Modo maintains MW and MWh per asset and drops an asset from the index on days
  when metered data contradicts them. Here both are inputs and nothing is excluded.
- **Excluded by both**: tolls and floors, TNUoS/DUoS, local flexibility, bilateral contracts.
- **Timing**: Modo's values stay open to revision as settlement runs arrive. This tool uses
  whatever is published when it runs; rerun later for firmer numbers.
"""


def markdown_report(res: Result) -> str:
    a, w = res.asset, res.window
    full = all(abs(s.days - w.days) < 1e-6 for s in res.streams)
    times = sorted(r["fetched_at"] for r in res.requests)
    cached = sum(r["from_cache"] for r in res.requests)
    parts = [
        f"# BESS revenue estimate: {a.name}, {w.label}",
        "",
        f"- Elexon BMU `{a.bmu}`, NESO auction unit `{a.auction_unit}`, {a.mw:g} MW / {a.mwh:g} MWh",
        f"- Requested window: settlement days {w.first_day} to {w.last_day} ({w.days:.2f} days)",
        f"- Run at {_t(res.run_at)} UTC",
        "",
        "## Revenue stack",
        "",
        stack_table(res),
        "",
    ]
    mod = [s for s in res.streams if s.kind == "modelled"]
    for s in mod:
        parts += [
            f"Modelled range for *{s.label}*: low {_money(res.annual(s, s.low))}, central {_money(res.annual(s))}, "
            f"high {_money(res.annual(s, s.high))} GBP/MW/year (GBP {_money(s.low)} / {_money(s.gbp)} / {_money(s.high)}).",
            "",
        ]
    if not full:
        parts += [
            "**Coverage is incomplete.** Each stream is annualised on the days it actually covers (table below), "
            "not on the full month. Nothing is extrapolated beyond that scaling.",
            "",
        ]
    parts += ["## Window covered per stream", "", _coverage(res), "", "## Notes from this run", ""]
    parts += [f"- {n}" for n in res.notes] or ["- none"]
    parts += ["", "## Assumptions", ""]
    parts += [f"{i}. {t}" for i, t in enumerate(_assumptions(res), 1)]
    parts += [
        "",
        "## Differences from Modo's leaderboard",
        "",
        MODO_NOTE,
        "## Data",
        "",
        "- Elexon Insights API, https://data.elexon.co.uk/bmrs/api/v1 (PN, BOALF, EBOCF, BOAV, MID, system prices, B1610)",
        "- NESO data portal, dataset `eac-auction-results`, resource `a63ab354-7e68-44c2-ad96-c6f920c30e85`",
        f"- {len(res.requests)} requests, {cached} served from the local cache"
        + (f"; data fetched between {times[0][:16]} and {times[-1][:16]} UTC" if times else ""),
        "",
    ]
    return "\n".join(parts)


def write_outputs(res: Result, out_dir: str | Path) -> Path:
    d = Path(out_dir) / f"{res.asset.bmu}_{res.window.label}"
    d.mkdir(parents=True, exist_ok=True)
    daily = res.daily.copy()
    daily["total_from_data"] = daily[[c for c in daily.columns if c != "imbalance_modelled"]].sum(axis=1)
    daily.round(2).to_csv(d / "daily.csv")
    (d / "report.md").write_text(markdown_report(res))
    return d


def leaderboard(results: list[Result]) -> str:
    def row(r: Result):
        def grp(prefix):
            return sum(r.annual(s) or 0.0 for s in r.streams if s.key.startswith(prefix))
        return [r.asset.name, f"{r.asset.mw:g}", f"{r.asset.mwh / r.asset.mw:.1f}h", grp("response"), grp("reserve"), grp("bm"),
                grp("wholesale"), grp("imbalance"), grp("capacity_market"), r.total(("observed", "modelled", "input"))[1]]
    rows = sorted((row(r) for r in results), key=lambda x: -x[-1])
    out = [[str(i)] + r[:3] + [_money(v) for v in r[3:]] for i, r in enumerate(rows, 1)]
    return _md(["#", "Asset", "MW", "Dur", "Response", "Reserve", "BM", "Wholesale", "Imbalance", "CM (input)", "Total GBP/MW/yr"],
               out, right=set(range(2, 11)))
