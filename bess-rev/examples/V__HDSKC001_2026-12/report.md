# BESS revenue estimate: V__HDSKC001, 2026-12

- Elexon BMU `V__HDSKC001`, NESO auction unit `AG-DSK01H`, 25 MW / 50 MWh
- Requested window: settlement days 2026-12-01 to 2026-12-24 (24.00 days)
- Run at 2026-12-23 22:31 UTC

## Revenue stack

| Stream                          | Basis    |      GBP | GBP/MW | GBP/MW/year |  Days |
|---------------------------------|----------|---------:|-------:|------------:|------:|
| Response DCL                    | data     |      876 |     35 |         533 | 24.00 |
| Response DCH                    | data     |    3,156 |    126 |       1,920 | 24.00 |
| Response DML                    | data     |   20,720 |    829 |      12,604 | 24.00 |
| Response DRL                    | data     |  149,006 |  5,960 |      90,645 | 24.00 |
| Response DRH                    | data     |      -60 |     -2 |         -36 | 24.00 |
| Reserve (BR/QR/SR)              | data     |        0 |      0 |           0 | 24.00 |
| Balancing Mechanism             | data     |        0 |      0 |           0 | 22.92 |
| Wholesale (PN x price)          | data     | -191,943 | -7,678 |    -122,285 | 22.92 |
| Response energy at system price | MODELLED |  140,997 |  5,640 |      89,665 | 22.96 |
| **Total from data**             |          |  -18,245 |   -730 |     -16,619 |       |
| **Total incl. modelled/input**  |          |  122,752 |  4,910 |      73,046 |       |

Modelled range for *Response energy at system price*: low 44,832, central 89,665, high 134,497 GBP/MW/year (GBP 70,499 / 140,997 / 211,496).

**The window is incomplete.** Each stream is annualised on the days it actually covers (table below), not on the full month. Nothing is extrapolated beyond that scaling.

## Window covered per stream

| Stream                          | From (UTC)       | To (UTC)         |  Days | Detail                                                                                                  |
|---------------------------------|------------------|------------------|------:|---------------------------------------------------------------------------------------------------------|
| Response DCL                    | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 1 rows, 12 MW-blocks                                                                                    |
| Response DCH                    | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 74 rows, 924 MW-blocks                                                                                  |
| Response DML                    | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 18 rows, 380 MW-blocks                                                                                  |
| Response DRL                    | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 101 rows, 2311 MW-blocks                                                                                |
| Response DRH                    | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | 1 rows, 15 MW-blocks                                                                                    |
| Reserve (BR/QR/SR)              | 2026-11-30 23:00 | 2026-12-24 23:00 | 24.00 | no accepted volume                                                                                      |
| Balancing Mechanism             | 2026-12-01 00:00 | 2026-12-23 22:00 | 22.92 | 0 acceptances                                                                                           |
| Wholesale (PN x price)          | 2026-12-01 00:00 | 2026-12-23 22:00 | 22.92 | Elexon Market Index Data (volume-weighted); PN export 303 MWh, import 1,599 MWh                         |
| Response energy at system price | 2026-11-30 23:00 | 2026-12-23 22:00 | 22.96 | utilisation DCL 0.003, DCH 0.003, DML 0.01, DRL 0.1, DRH 0.1; net +873.3 MWh (export 873.3, import 0.0) |

## Notes from this run

- Elexon reference list confirms `V__HDSKC001` = NGC name `AG-DSK01H`.
- PN throughput: 0.26 export cycles/day; export/import ratio 0.19 (a ratio far from the round-trip efficiency means energy moved outside the PN).

## Assumptions

1. Asset size is as given: 25 MW / 50 MWh. All GBP/MW figures divide by 25 MW.
2. Annualised = GBP / MW x 365 / days covered, per stream. Streams can cover different numbers of days (auction results are published a day ahead; settlement data lags), so the annual total is the sum of per-stream annual figures and the GBP total mixes windows.
3. Elexon streams use settlement days (00:00-24:00 UK time); NESO streams use EFA days (23:00-23:00 UK time).
4. Response and reserve: executedQuantity x clearingPrice x row duration. Availability payments only; no performance penalties or non-delivery deductions.
5. Balancing Mechanism: Elexon indicative cashflows (EBOCF), i.e. accepted volume x bid/offer price per settlement period. Indicative, before settlement reruns.
6. Wholesale: PN energy per settlement period (trapezoid integration) x the reference price. Export is revenue, import is cost. The PN is a plan, not metered output, and the real contract prices are unknown. No losses, network charges, supplier levies or trading fees.
7. Wholesale reference price: `mid` (Elexon Market Index Data, volume-weighted across providers; a short-term intraday index, not the day-ahead auction).
8. Response energy (MODELLED, method `util`): each half hour, low services export and high services import contracted MW x utilisation x 0.5 h, valued at the system price. Utilisation (defaults): DCL 0.003, DCH 0.003, DML 0.01, DMH 0.01, DRL 0.1, DRH 0.1. Range = 0.5x to 1.5x the central utilisation. Utilisation is flat in time, so the link between frequency and system price is ignored.
9. Whether response energy is cash-settled at the system price depends on how ABSVD is applied to the unit's energy account; this was not verified. Treat the modelled line as indicative and read the two totals separately.
10. Capacity Market: not included (no `--cm-gbp-per-mw-year` given).
11. Not covered: any other contract (tolls, floors, DNO services, embedded benefits), and all costs.

## Differences from Modo's leaderboard

Modo's methodology page (https://modoenergy.com/methodology/gb) could not be read from the
environment this tool was built in, so the points below are **unverified** and from general
knowledge of the GB leaderboard:

- Modo is understood to estimate wholesale revenue from scheduled volumes against day-ahead and
  intraday prices (EPEX/N2EX). This tool uses Elexon Market Index Data or the system price
  instead, because those are the half-hourly prices available without a licence.
- Modo is understood to include imbalance in its stack. Here response energy is a separate,
  explicitly modelled line with a range.
- Modo uses its own asset database for MW and duration; here both are user inputs.
- Capacity Market is a user input here, not derived from the CM register.

## Data

- Elexon Insights API, https://data.elexon.co.uk/bmrs/api/v1 (PN, BOALF, EBOCF, BOAV, MID, system prices)
- NESO data portal, dataset `eac-auction-results`, resource `a63ab354-7e68-44c2-ad96-c6f920c30e85`
- 39 requests, 37 served from the local cache; data fetched between 2026-12-23T22:28 and 2026-12-23T22:31 UTC
