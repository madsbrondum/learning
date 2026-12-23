# BESS revenue estimate: V__HDSKC001, 2026-12

- Elexon BMU `V__HDSKC001`, NESO auction unit `AG-DSK01H`, 25 MW / 50 MWh
- Requested window: settlement days 2026-12-01 to 2026-12-24 (24.00 days)
- Run at 2026-12-23 22:36 UTC

## Revenue stack

| Stream                        | Basis |      GBP | GBP/MW | GBP/MW/year |  Days |
|-------------------------------|-------|---------:|-------:|------------:|------:|
| Response DCL                  | data  |      876 |     35 |         533 | 24.00 |
| Response DCH                  | data  |    3,156 |    126 |       1,920 | 24.00 |
| Response DML                  | data  |   20,720 |    829 |      12,604 | 24.00 |
| Response DRL                  | data  |  149,006 |  5,960 |      90,645 | 24.00 |
| Response DRH                  | data  |      -60 |     -2 |         -36 | 24.00 |
| Reserve (BR/QR/SR)            | data  |        0 |      0 |           0 | 24.00 |
| Balancing Mechanism           | data  |        0 |      0 |           0 | 22.92 |
| Wholesale (PN x price)        | data  | -191,943 | -7,678 |    -122,285 | 22.92 |
| Imbalance (metered - PN - BM) | data  |  103,757 |  4,150 |     100,990 | 15.00 |
| **Total from data**           |       |   85,511 |  3,420 |      84,371 |       |

**Coverage is incomplete.** Each stream is annualised on the days it actually covers (table below), not on the full month. Nothing is extrapolated beyond that scaling.

## Window covered per stream

| Stream                        | From (UTC)       | To (UTC)         |  Days | Detail                                                                                                                     |
|-------------------------------|------------------|------------------|------:|----------------------------------------------------------------------------------------------------------------------------|
| Response DCL                  | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 1 rows, 12 MW-blocks                                                                                                       |
| Response DCH                  | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 74 rows, 924 MW-blocks                                                                                                     |
| Response DML                  | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 18 rows, 380 MW-blocks                                                                                                     |
| Response DRL                  | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 101 rows, 2311 MW-blocks                                                                                                   |
| Response DRH                  | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 1 rows, 15 MW-blocks                                                                                                       |
| Reserve (BR/QR/SR)            | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | no accepted volume                                                                                                         |
| Balancing Mechanism           | 2026-12-01 00:00 | 2026-12-23 22:00 | 22.92 | 0 acceptances                                                                                                              |
| Wholesale (PN x price)        | 2026-12-01 00:00 | 2026-12-23 22:00 | 22.92 | Elexon Market Index Data (volume-weighted); PN export 303 MWh, import 1,599 MWh                                            |
| Imbalance (metered - PN - BM) | 2026-12-01 00:00 | 2026-12-17 00:00 | 15.00 | 15 settlement days with metered data (runs: II 672, SF 48); metered export 679 MWh, import 786 MWh; net imbalance +648 MWh |

## Notes from this run

- Elexon reference list confirms `V__HDSKC001` = NGC name `AG-DSK01H` (BMU type V).
- PN throughput: 0.26 export cycles/day; export/import ratio 0.19 (a ratio far from the round-trip efficiency means energy moved outside the PN).
- Metered volumes cover 15.0 of the 22.9 days that prices cover; Elexon publishes them about a week after delivery. The imbalance line is annualised on its own days.

## Assumptions

1. Asset size is as given: 25 MW / 50 MWh. All GBP/MW figures divide by 25 MW.
2. Annualised = GBP / MW x 365 / days covered, per stream. Streams can cover different numbers of days (auction results are published a day ahead; settlement data lags), so the annual total is the sum of per-stream annual figures and the GBP total mixes windows.
3. Elexon streams use settlement days (00:00-24:00 UK time); NESO streams use EFA days (23:00-23:00 UK time).
4. Response and reserve: executedQuantity x clearingPrice x row duration. Availability payments only; no performance penalties or non-delivery deductions.
5. Balancing Mechanism: Elexon indicative cashflows (EBOCF), i.e. accepted volume x bid/offer price per settlement period. Indicative, before settlement reruns.
6. Wholesale: PN energy per settlement period (trapezoid integration) x the reference price. Export is revenue, import is cost. The PN is a plan, not metered output, and the real contract prices are unknown. No losses, network charges, supplier levies or trading fees.
7. Wholesale reference price: `mid` (Elexon Market Index Data, volume-weighted across providers; a short-term intraday index, not the day-ahead auction).
8. Imbalance (data, method `metered`): (metered volume - PN volume - BM accepted volume) x system price per settlement period, with metered volume from Elexon B1610 (latest settlement run). This is Modo's formula for Virtual Lead Party (secondary) BM Units, where response energy is not removed by ABSVD and so is settled as imbalance. Only days with published metered data are counted.
9. Capacity Market: not included (no `--cm-gbp-per-mw-year` given).
10. Not covered: any other contract (tolls, floors, DNO services, embedded benefits), and all costs.

## Differences from Modo's leaderboard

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

## Data

- Elexon Insights API, https://data.elexon.co.uk/bmrs/api/v1 (PN, BOALF, EBOCF, BOAV, MID, system prices, B1610)
- NESO data portal, dataset `eac-auction-results`, resource `a63ab354-7e68-44c2-ad96-c6f920c30e85`
- 40 requests, 39 served from the local cache; data fetched between 2026-12-23T22:28 and 2026-12-23T22:36 UTC
