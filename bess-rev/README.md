# bess-rev

Estimate the monthly revenue stack of one GB battery in GBP/MW/year from public data, in
the style of the Modo Energy leaderboard. No API keys.

This folder is self-contained (own `pyproject.toml`, tests, cache), so it can be moved to
another folder or its own repository as is.

## Install and run

```bash
pip install -e ".[dev]"      # Python 3.11+
bess-rev --bmu V__HDSKC001 --auction-unit AG-DSK01H --mw 25 --mwh 50 --month 2026-12
```

It prints the table and writes `out/<bmu>_<month>/report.md` and `daily.csv`. See
`examples/` for a real run.

| Option | Meaning |
|---|---|
| `--bmu`, `--auction-unit` | Elexon BMU id and NGC name (NESO `auctionUnit`). Both are required; the tool checks the pair against the Elexon reference list and warns if they differ. |
| `--mw`, `--mwh` | Asset size. Inputs, not looked up. |
| `--month YYYY-MM` | Month to estimate. |
| `--until YYYY-MM-DD` | Last day to include. Use it to reproduce an earlier part-month run. |
| `--price-ref mid\|system` | Wholesale reference price. Default `mid`. |
| `--imbalance-method auto\|metered\|util\|balance\|none` | Imbalance / response energy. Default `auto`: `metered` for secondary (V__) units, `util` if no metered data yet, nothing for primary units. |
| `--util-dcl` ... `--util-drh` | Utilisation per product for `util`. |
| `--rte` | Round-trip efficiency for `balance`. Default 0.85. |
| `--cm-gbp-per-mw-year` | Capacity Market income. Input only, reported on its own line. |
| `--compare assets.yaml` | Run several assets and print a ranked leaderboard. |
| `--find TEXT` | Search the BMU reference list by id, NGC name, lead party or unit name. |
| `--refresh`, `--offline` | Ignore the cache / use only the cache. |

```bash
bess-rev --find danske
bess-rev --compare assets.yaml --month 2026-12
pytest
```

## Data sources

**Elexon Insights API**, `https://data.elexon.co.uk/bmrs/api/v1`

| Use | Endpoint |
|---|---|
| Physical notifications | `/balancing/physical?bmUnit=&from=&to=&dataset=PN` |
| Acceptances (BOALF) | `/balancing/acceptances?bmUnit=&from=&to=` |
| BM cashflows (EBOCF) | `/balancing/settlement/indicative/cashflows/all/{bid\|offer}/{date}?bmUnit=` |
| BM accepted volumes (BOAV) | `/balancing/settlement/acceptance/volumes/all/{bid\|offer}/{date}?bmUnit=` |
| Market index price (MID) | `/balancing/pricing/market-index?from=&to=` |
| System price | `/balancing/settlement/system-prices/{date}` |
| Metered volume (B1610) | `/datasets/B1610/stream?settlementDateFrom=&settlementDateTo=&bmUnit=` |
| BMU reference | `/reference/bmunits/all` |

**NESO data portal**, `https://api.neso.energy/api/3/action/datastore_search_sql`, dataset
`eac-auction-results`, resource "Results By Unit" `a63ab354-7e68-44c2-ad96-c6f920c30e85`.

### Checked against the live APIs (2026-12-23)

- `/balancing/physical` and `/balancing/pricing/market-index` have the same limit as
  acceptances: from/to must not span more than 7 days inclusive. All three are paged in
  6-day chunks. from/to are inclusive, so chunk edges repeat rows; they are de-duplicated.
- Market Index Data comes per provider (`APXMIDP`, `N2EXMIDP`). N2EX rows are zero price
  and zero volume, so prices are volume-weighted and zero-volume rows dropped.
- System prices come one settlement date per call. GB has a single imbalance price, so
  `systemSellPrice` is used.
- EBOCF gives accepted volume x bid/offer price per settlement period, from the unit's
  side (positive = paid to the unit). That is used for BM revenue instead of rebuilding it
  from BOD and BOALF. It is only requested for days that have acceptances.
- NESO timestamps are UTC all year: the first EFA block starts 23:00 in winter and 22:00
  in summer (seen on 2026-03-31), i.e. 23:00 UK time.
- Response blocks are 4 hours, but 5 hours on the October clock-change day (and
  presumably 3 in March). Revenue uses each row's own duration, never a fixed 4.
- The same NESO resource holds reserve: Balancing Reserve (`PBR`, `NBR`), Quick Reserve
  (`PQR`, `NQR`) and Slow Reserve (`PSR`, `NSR`), all in 30-minute rows with
  `clearingPrice` in GBP/MW/h. They are reported per service.

- Elexon publishes settlement metered volumes (B1610) per BMU, including secondary
  (V__) units, about a week after delivery. That makes imbalance computable from data.
- Modo's methodology (https://modoenergy.com/methodology/gb, dated 15 December 2026) was
  read. Every report carries a "Differences from Modo's leaderboard" section. The main
  ones: Modo prices PN volume at licensed day-ahead and EPEX intraday prices where this
  tool uses Elexon MID or the system price, and Modo derives Capacity Market income
  where this tool takes an input.

### Not checked

- The 3-hour block on the March clock-change day (only the 5-hour October one was seen).
- BM cashflows against a settled statement. EBOCF is indicative.

## Method and assumptions

1. **Window.** Elexon streams use settlement days (00:00-24:00 UK time). NESO streams use
   EFA days (23:00-23:00 UK time). All times are UTC internally; settlement period
   labels come from Elexon fields.
2. **Response and reserve** (data): `executedQuantity x clearingPrice x hours` per row.
   Availability only; no performance penalties.
3. **Balancing Mechanism** (data): sum of Elexon indicative cashflows for offers and bids.
   Zero acceptances gives zero. Indicative, before settlement reruns.
4. **Wholesale** (data x reference price): PN segments integrated as trapezoids to MWh
   per settlement period, times the reference price. Export is revenue, import is cost.
   The PN is a plan, not a meter reading, and actual trade prices are unknown. `mid` is a
   short-term intraday index, not the day-ahead auction. Where a period has no MID price
   the system price is used and the count is reported.
5. **Imbalance** (data, method `metered`): `(metered - PN - BM accepted volume) x system
   price` per settlement period, with metered volume from Elexon B1610. This is Modo's
   formula for secondary (Virtual Lead Party) BM Units, whose response energy is not
   removed by ABSVD and so settles as imbalance. Only days with metered data count, so in
   a recent month this line covers fewer days than the others. For primary BM Units ABSVD
   removes response energy and the ABSVD volume is not published per unit, so `auto`
   reports no imbalance for them.
6. **Response energy** (modelled, low/central/high), for when metered data is missing:
   - `util`: each half hour, low services (DCL, DML, DRL) export and high services
     (DCH, DMH, DRH) import `contracted MW x utilisation x 0.5 h`, valued at the system
     price. Defaults: DC 0.003, DM 0.01, DR 0.10, rough figures from the service delivery
     curves and typical GB frequency. Range is 0.5x to 1.5x.
   - `balance`: walk state of charge through the PN with the round-trip efficiency;
     whatever would push it outside 0..MWh is taken as energy exchanged outside the PN,
     valued at the system price in that period. Range from RTE +/- 0.05 and start SoC
     0-100%. Good for the amount of energy, poor for its timing.
   Modelled lines are marked `MODELLED` and kept out of "Total from data".
7. **Capacity Market**: input only.
8. **Normalising**: GBP/MW divides by `--mw`. Annualised = GBP/MW x 365 / days covered,
   per stream. In a part month the streams cover different days (auction results run a
   day ahead, settlement data lags), so each is scaled on its own coverage, the annual
   total is the sum of those, and the report lists every stream's window. Nothing is
   extrapolated beyond that scaling.
9. Not included: tolls, floors, DNO services, embedded benefits, network charges, losses,
   fees, and all costs.

A PN-led asset that sells response will usually show a negative wholesale line: its PN
buys the energy that the response service then exports. For that kind of asset the
wholesale line must be read together with the imbalance line.

## Cache

Every response is stored in `.bess_rev_cache/<sha256 of URL>.json` with its URL and fetch
time, so reruns make no requests. One exception keeps part-month runs honest: a response
fetched before its own time range had finished is downloaded again once it is over six
hours old. `--offline` turns that off, `--refresh` re-downloads everything. Requests are
sequential with a short pause and back off on 429/5xx.

## Regression check

`bess-rev --bmu V__HDSKC001 --auction-unit AG-DSK01H --mw 25 --mwh 50 --month 2026-12 --until 2026-12-24`
gives response revenue of GBP 173,697.68 over 24 days = GBP 105.7k/MW/year, and zero
acceptances, matching the manual run of 2026-12-23.

## Layout

```
bess_rev/calc.py     pure maths: windows, chunking, trapezoids, revenue, annualising
bess_rev/http.py     cached, retrying GET
bess_rev/elexon.py   Elexon endpoints
bess_rev/neso.py     NESO auction results
bess_rev/model.py    builds the stack
bess_rev/report.py   table, CSV, markdown, leaderboard
bess_rev/cli.py      bess-rev
```
