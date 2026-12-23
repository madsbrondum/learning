"""Pure calculations: no network, no disk. Everything here is unit tested."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

UTC = timezone.utc
LONDON = ZoneInfo("Europe/London")

LOW_PRODUCTS = ("DCL", "DML", "DRL")  # deliver by exporting when frequency is low
HIGH_PRODUCTS = ("DCH", "DMH", "DRH")  # deliver by importing when frequency is high
RESPONSE_PRODUCTS = ("DCL", "DCH", "DML", "DMH", "DRL", "DRH")


def _local_midnight_utc(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=LONDON).astimezone(UTC)


@dataclass(frozen=True)
class Window:
    """A run of whole GB settlement days (Europe/London clock days), held in UTC.

    Elexon data uses settlement days (00:00-24:00 local). NESO auction data uses EFA
    days, which start at 23:00 local the evening before, so the EFA window is the
    settlement window shifted one hour earlier.
    """

    label: str
    first_day: date
    last_day: date  # inclusive

    @property
    def start(self) -> datetime:
        return _local_midnight_utc(self.first_day)

    @property
    def end(self) -> datetime:
        return _local_midnight_utc(self.last_day + timedelta(days=1))

    @property
    def efa_start(self) -> datetime:
        return self.start - timedelta(hours=1)

    @property
    def efa_end(self) -> datetime:
        return self.end - timedelta(hours=1)

    @property
    def days(self) -> float:
        return days_between(self.start, self.end)

    @property
    def settlement_dates(self) -> list[date]:
        n = (self.last_day - self.first_day).days + 1
        return [self.first_day + timedelta(days=i) for i in range(n)]


def month_window(month: str, until: date | None = None) -> Window:
    """Window for 'YYYY-MM', optionally cut short at `until` (inclusive last day)."""
    year, mon = (int(x) for x in month.split("-"))
    first = date(year, mon, 1)
    last = (date(year + (mon == 12), mon % 12 + 1, 1)) - timedelta(days=1)
    if until is not None:
        if until < first:
            raise ValueError(f"--until {until} is before the start of {month}")
        last = min(last, until)
    return Window(label=month, first_day=first, last_day=last)


def days_between(start: datetime, end: datetime) -> float:
    return max((end - start).total_seconds(), 0.0) / 86400.0


def chunk_ranges(start: datetime, end: datetime, max_days: int = 6) -> list[tuple[datetime, datetime]]:
    """Split [start, end) into contiguous chunks no longer than `max_days`.

    Elexon rejects ranges over 7 days inclusive, so 6 days is the safe size.
    """
    if max_days <= 0:
        raise ValueError("max_days must be positive")
    out = []
    step = timedelta(days=max_days)
    a = start
    while a < end:
        b = min(a + step, end)
        out.append((a, b))
        a = b
    return out


def segment_split_mwh(level_from: float, level_to: float, hours: float) -> tuple[float, float]:
    """Trapezoid area of one linear segment, split into (export_mwh, import_mwh), both >= 0.

    A ramp through zero contributes to both sides.
    """
    lf, lt = float(level_from), float(level_to)
    if lf >= 0 and lt >= 0:
        return (lf + lt) / 2 * hours, 0.0
    if lf <= 0 and lt <= 0:
        return 0.0, -(lf + lt) / 2 * hours
    x = lf / (lf - lt)  # fraction of the segment before the zero crossing
    a1 = lf / 2 * x * hours
    a2 = lt / 2 * (1 - x) * hours
    return max(a1, 0) + max(a2, 0), -(min(a1, 0) + min(a2, 0))


def segment_mwh(level_from: float, level_to: float, hours: float) -> float:
    """Net trapezoid energy of one segment (export positive)."""
    return (float(level_from) + float(level_to)) / 2 * hours


PN_PERIOD_COLUMNS = ["settlementDate", "settlementPeriod", "start", "export_mwh", "import_mwh", "net_mwh"]


def pn_energy_by_period(segments: pd.DataFrame) -> pd.DataFrame:
    """Integrate PN segments to MWh per settlement period.

    Expects Elexon columns settlementDate, settlementPeriod, timeFrom, timeTo (tz-aware),
    levelFrom, levelTo. Settlement period labels are taken from Elexon, not recomputed.
    """
    if segments.empty:
        return pd.DataFrame(columns=PN_PERIOD_COLUMNS)
    df = segments.drop_duplicates(subset=["timeFrom", "timeTo"]).copy()
    hours = (df["timeTo"] - df["timeFrom"]).dt.total_seconds() / 3600
    split = [segment_split_mwh(a, b, h) for a, b, h in zip(df["levelFrom"], df["levelTo"], hours)]
    df["export_mwh"] = [s[0] for s in split]
    df["import_mwh"] = [s[1] for s in split]
    out = (
        df.groupby(["settlementDate", "settlementPeriod"], as_index=False)
        .agg(start=("timeFrom", "min"), export_mwh=("export_mwh", "sum"), import_mwh=("import_mwh", "sum"))
        .sort_values("start", ignore_index=True)
    )
    out["start"] = out["start"].dt.floor("30min")
    out["net_mwh"] = out["export_mwh"] - out["import_mwh"]
    return out[PN_PERIOD_COLUMNS]


def auction_revenue(rows: pd.DataFrame) -> pd.DataFrame:
    """Add `hours` and `revenue` to NESO auction rows.

    revenue = executedQuantity (MW) x clearingPrice (GBP/MW/h) x delivery hours. Hours come
    from the row itself: EFA blocks are 4 h, but 3 h or 5 h on clock-change days.
    """
    df = rows.copy()
    df["hours"] = (df["deliveryEnd"] - df["deliveryStart"]).dt.total_seconds() / 3600
    df["revenue"] = df["executedQuantity"] * df["clearingPrice"] * df["hours"]
    return df


def efa_date(delivery_start: pd.Series) -> pd.Series:
    """EFA day label: the local date after adding one hour (EFA day starts 23:00 local)."""
    return (delivery_start.dt.tz_convert(LONDON) + pd.Timedelta(hours=1)).dt.date


def annualise(gbp: float, mw: float, days: float) -> float | None:
    """GBP over `days` -> GBP/MW/year. None when there is no window to scale from."""
    if mw <= 0:
        raise ValueError("mw must be positive")
    if days <= 0:
        return None
    return gbp / mw * 365.0 / days


def contracted_mw_by_half_hour(rows: pd.DataFrame) -> pd.DataFrame:
    """Expand response rows to one record per half hour: columns start, product, mw."""
    recs = []
    for prod, qty, a, b in zip(rows["auctionProduct"], rows["executedQuantity"], rows["deliveryStart"], rows["deliveryEnd"]):
        for t in pd.date_range(a, b, freq="30min", inclusive="left"):
            recs.append((t, prod, qty))
    df = pd.DataFrame(recs, columns=["start", "product", "mw"])
    if df.empty:
        return df
    return df.groupby(["start", "product"], as_index=False)["mw"].sum()


def response_energy_from_utilisation(contracted: pd.DataFrame, util: dict[str, float]) -> pd.Series:
    """Net response energy (MWh, export positive) per half hour from utilisation factors.

    Low products export contracted MW x util x 0.5 h; high products import the same.
    """
    if contracted.empty:
        return pd.Series(dtype=float)
    sign = contracted["product"].map(lambda p: 1.0 if p in LOW_PRODUCTS else -1.0)
    u = contracted["product"].map(lambda p: util.get(p, 0.0))
    return (contracted["mw"] * u * sign * 0.5).groupby(contracted["start"]).sum()


def response_energy_from_balance(periods: pd.DataFrame, mwh: float, rte: float, soc0_frac: float = 0.5) -> pd.Series:
    """Energy the battery must have exchanged outside its PN to stay within 0..mwh.

    Walk state of charge through the PN periods: imports add import x sqrt(rte), exports
    remove export / sqrt(rte). Charge above capacity must have left as (unscheduled)
    export; charge below zero must have arrived as import. Returns MWh at the meter per
    period, export positive, indexed by period start.
    """
    eff = rte**0.5
    soc = mwh * soc0_frac
    out = []
    for exp, imp in zip(periods["export_mwh"], periods["import_mwh"]):
        soc += imp * eff - exp / eff
        e = 0.0
        if soc > mwh:
            e = (soc - mwh) * eff
            soc = mwh
        elif soc < 0:
            e = soc / eff
            soc = 0.0
        out.append(e)
    return pd.Series(out, index=periods["start"].values, dtype=float)
