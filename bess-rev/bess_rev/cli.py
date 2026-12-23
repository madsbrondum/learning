"""Command line entry point: bess-rev."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from . import elexon, report
from .calc import RESPONSE_PRODUCTS, month_window
from .http import Client, HttpError
from .model import DEFAULT_UTIL, Asset, Options, estimate


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bess-rev", description="Estimate a GB battery's revenue stack in GBP/MW/year from public data.")
    a = p.add_argument_group("asset (or use --compare)")
    a.add_argument("--bmu", help="Elexon BMU id, e.g. V__HDSKC001")
    a.add_argument("--auction-unit", help="NGC name as used in NESO auction results, e.g. AG-DSK01H")
    a.add_argument("--mw", type=float, help="rated power, MW")
    a.add_argument("--mwh", type=float, help="energy capacity, MWh")
    a.add_argument("--name", default="", help="display name")
    a.add_argument("--cm-gbp-per-mw-year", type=float, default=0.0, help="Capacity Market income (input, reported separately)")
    p.add_argument("--month", help="YYYY-MM")
    p.add_argument("--until", type=date.fromisoformat, help="last day to include (YYYY-MM-DD), to reproduce an earlier part-month run")
    p.add_argument("--compare", metavar="YAML", help="rank several assets from a YAML file")
    p.add_argument("--find", metavar="TEXT", help="search the Elexon BMU reference list and exit")
    m = p.add_argument_group("method")
    m.add_argument("--price-ref", choices=["mid", "system"], default="mid", help="wholesale reference price (default mid)")
    m.add_argument("--imbalance-method", choices=["auto", "metered", "util", "balance", "none"], default="auto",
                   help="imbalance / response energy: auto picks metered for secondary (V) units, falling back to util (default auto)")
    m.add_argument("--rte", type=float, default=0.85, help="round-trip efficiency for the balance method (default 0.85)")
    for prod in RESPONSE_PRODUCTS:
        m.add_argument(f"--util-{prod.lower()}", type=float, default=DEFAULT_UTIL[prod], metavar="X",
                       help=f"{prod} utilisation (default {DEFAULT_UTIL[prod]:g})")
    o = p.add_argument_group("output and cache")
    o.add_argument("--out-dir", default="out")
    o.add_argument("--cache-dir", default=".bess_rev_cache")
    o.add_argument("--refresh", action="store_true", help="ignore the cache and download again")
    o.add_argument("--offline", action="store_true", help="use only the cache")
    return p


def _options(args) -> Options:
    util = {prod: getattr(args, f"util_{prod.lower()}") for prod in RESPONSE_PRODUCTS}
    return Options(price_ref=args.price_ref, imbalance_method=args.imbalance_method, rte=args.rte, util=util)


def load_assets(path: str) -> list[Asset]:
    import yaml

    doc = yaml.safe_load(Path(path).read_text())
    items = doc["assets"] if isinstance(doc, dict) else doc
    return [Asset(**item) for item in items]


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    client = Client(cache_dir=args.cache_dir, refresh=args.refresh, offline=args.offline)
    try:
        if args.find:
            hits = elexon.find_bmus(client, args.find)
            print(hits.to_string(index=False) if len(hits) else "no match")
            return 0
        if not args.month:
            p.error("--month is required")
        window = month_window(args.month, args.until)
        opts = _options(args)
        if args.compare:
            results = []
            for asset in load_assets(args.compare):
                print(f"... {asset.name}", file=sys.stderr)
                res = estimate(asset, window, client, opts)
                report.write_outputs(res, args.out_dir)
                results.append(res)
            board = report.leaderboard(results)
            title = f"Leaderboard {window.label} (GBP/MW/year, each stream annualised on days covered)"
            print(f"\n{title}\n\n{board}\n")
            out = Path(args.out_dir) / f"leaderboard_{window.label}.md"
            out.write_text(f"# {title}\n\n{board}\n")
            print(f"Per-asset reports and {out.name} written to {args.out_dir}/")
            return 0
        missing = [f for f in ("bmu", "auction_unit", "mw", "mwh") if getattr(args, f) is None]
        if missing:
            p.error("missing: " + ", ".join("--" + f.replace("_", "-") for f in missing))
        asset = Asset(args.bmu, args.auction_unit, args.mw, args.mwh, args.name, args.cm_gbp_per_mw_year)
        res = estimate(asset, window, client, opts)
    except (HttpError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    d = report.write_outputs(res, args.out_dir)
    print(f"\n{asset.name}  {window.label}  ({asset.mw:g} MW / {asset.mwh:g} MWh)\n")
    print(report.stack_table(res))
    for s in res.streams:
        if s.kind == "modelled":
            print(f"\nModelled range, GBP/MW/year: low {report._money(res.annual(s, s.low))} / "
                  f"central {report._money(res.annual(s))} / high {report._money(res.annual(s, s.high))}")
    if any(abs(s.days - window.days) > 1e-6 for s in res.streams):
        print(f"\nCoverage incomplete (requested {window.days:.2f} days): each stream is annualised on its own days covered.")
    for n in res.notes:
        if n.startswith("WARNING"):
            print("\n" + n)
    print(f"\nWrote {d}/report.md and {d}/daily.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
