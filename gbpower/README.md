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

## The agent

`gbpower.agent` is a Claude agent (Opus 5.5, adaptive thinking) that answers market
questions by calling the fetchers above, running independent fetches in parallel.

```bash
ant auth login   # or set ANTHROPIC_API_KEY
gbpower-agent "How did imbalance prices compare with day-ahead on 1 December, and why?"
gbpower-agent    # interactive chat; follow-up questions keep the context
```

```python
from gbpower.agent import GBPowerAgent

agent = GBPowerAgent(effort="high")      # low | medium | high | xhigh | max
print(agent.ask("What did Dynamic Containment high clear at yesterday, by EFA block?"))
print(agent.ask("And how does that compare with last week?"))
```

How it's built:
- A plain Messages API tool loop, in `agent.py`, that you host.
- The system prompt stays fixed (the time goes in each question), so prompt caching
  covers the tools and the conversation.
- Server-side refusal fallback is on (`fallbacks="default"`).
- Tool errors go back to the model as `is_error` results so it can retry.
- An API error rolls the turn back, so a chat survives it.
- Tool results are compact JSON (column names once, rows as arrays, constant columns
  pulled out, mean/min/max of numeric columns, 300-row cap), about 9k tokens for a week
  of half-hourly imbalance prices.

To use the tools in your own loop: `gb.TOOLS` holds the definitions and
`gb.call_tool(name, args)` returns the JSON result.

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
