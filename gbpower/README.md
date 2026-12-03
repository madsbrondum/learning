# gbpower

Functions that fetch GB power market prices, built as tools an agent can call.
All sources are public and need no API key.

| What | Function | Source | Granularity |
|---|---|---|---|
| Day-ahead auction price | `day_ahead_prices` | Nord Pool N2EX | hourly |
| Imbalance prices (SSP/SBP) + NIV | `imbalance_prices` | Elexon BMRS (DISEBSP) | half-hourly |
| Net imbalance volume (outturn) | `net_imbalance_volume` | Elexon BMRS | half-hourly |
| Indicated imbalance (forecast) | `indicated_imbalance` | Elexon BMRS (IMBALNGC etc.) | half-hourly |
| Short-term traded VWAP | `market_index_prices`, `vwap` | Elexon BMRS (MID, EPEX) | half-hourly → any |
| BM activations (instructions) | `bm_activations` | Elexon BMRS (BOALF) | per acceptance |
| BM accepted volumes with prices | `bm_accepted_stack` | Elexon BMRS (ISPSTACK) | per period |
| Non-BM balancing actions | `balancing_services_adjustments` | Elexon BMRS (DISBSAD) | per period |
| Ancillary auctions (DC/DM/DR, BR, QR, SR) | `ancillary_auction_results` | NESO Data Portal (EAC) | 4h EFA / 30 min blocks |
| Capacity Market clearing prices | `capacity_market_clearing_prices` | NESO Data Portal (CM register) | per auction |

```bash
pip install -e ".[dev]"
pytest            # offline tests
pytest -m live    # hit the real APIs
```

```python
import gbpower as gb

gb.day_ahead_prices("2026-12-01", "2026-12-02")
gb.imbalance_prices("2026-12-01", "2026-12-01")
gb.vwap(gb.market_index_prices("2026-11-01", "2026-12-01"))          # daily VWAP
gb.ancillary_auction_results("2026-12-02", "2026-12-02", products=["DCH", "DCL"])
```

## Agent use

`gb.TOOLS` holds tool definitions in Anthropic Messages API format, and
`gb.call_tool(name, args)` runs one and returns JSON: rows capped at 500, summary
stats, and an `error` field instead of an exception, so the model can retry.

```python
resp = client.messages.create(model=..., tools=gb.TOOLS, messages=...)
for block in resp.content:
    if block.type == "tool_use":
        result = gb.call_tool(block.name, block.input)
```

## Conventions and caveats

- Timestamps returned are UTC (`tz=UTC`). Date arguments are inclusive settlement or
  delivery days; timestamp arguments are `[start, end)` in UTC.
- Elexon caps request windows (MID 7 days, BOALF/DISBSAD 1 day), so the client splits
  requests and removes duplicates at the joins (Elexon treats both ends as inclusive).
- `bm_accepted_stack` makes one call per period and side: 96 per day.
- Nord Pool: this uses the unofficial endpoint behind their Data Portal website. Their
  terms restrict commercial redistribution; for production, use their paid API. EPEX's
  GB day-ahead auction isn't publicly available.
- NESO resource IDs are constants in `neso.py`; NESO sometimes republishes datasets
  under new IDs.
