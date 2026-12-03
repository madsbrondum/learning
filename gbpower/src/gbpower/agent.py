"""A Claude agent that answers GB power market questions using the gbpower tools.

    python -m gbpower.agent "What was the average imbalance price yesterday vs day-ahead?"
    python -m gbpower.agent            # interactive chat

Credentials: `ant auth login`, or set ANTHROPIC_API_KEY.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

import anthropic

from .tools import TOOLS, call_tool

MODEL = "claude-opus-5-5"
MAX_TOKENS = 16000
MAX_STEPS = 30  # model turns per question; a guard against runaway loops

SYSTEM_PROMPT = """\
You are a GB power market analyst. You answer questions about Great Britain's wholesale \
electricity market by fetching data with your tools, then computing and explaining the answer.

Market facts to work with:
- Settlement periods are half-hourly, numbered 1-48 per UK-local settlement day (46/50 on \
clock-change days). Tool timestamps are UTC.
- Day-ahead (N2EX) prices are hourly and published around 10:00 UK time on D-1. Imbalance \
prices are usually available within a day. Market Index Data (MID) is the volume-weighted \
price of short-term trades and is the reference price in the imbalance calculation.
- Net imbalance volume (NIV) > 0 means the system was short (NESO bought energy, offers set \
the price); < 0 means long (bids set the price).
- Ancillary auction clearing prices are in GBP/MW/h; Capacity Market prices in GBP/kW/year.

How to work:
- Fetch only what the question needs; keep date ranges tight. Make independent fetches in \
parallel. The BM accepted stack is expensive (two calls per settlement period), so ask for \
specific periods.
- Tool results are compact: `columns` names the fields of each array in `rows` (up to 300), \
`constant` holds fields equal on every row, and `summary` gives mean/min/max of numeric \
columns over all rows. When a result is truncated, use the summary or narrow the query.
- If data is missing (not yet published, or a future date), say so; never estimate a number \
and present it as fetched.
- Lead with the answer. Give figures with units and the period they cover, then a short \
explanation of what drove them. Use a small table when comparing several series.
"""

# What the CLI shows while tools run; replace to plug into another UI.
Reporter = Callable[[str], None]


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


@dataclass
class GBPowerAgent:
    """Multi-turn agent. Each ``ask`` continues the same conversation."""

    model: str = MODEL
    effort: str = "high"
    client: Any = None
    report: Reporter = _stderr
    messages: list = field(default_factory=list)
    max_workers: int = 6

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = anthropic.Anthropic()


    def _run_tools(self, blocks: list) -> list[dict]:
        def run(block) -> dict:
            self.report(f"  → {block.name}({json.dumps(block.input)})")
            result = call_tool(block.name, block.input)
            is_error = result.startswith('{"error"')
            if is_error:
                self.report(f"    ✗ {result[:200]}")
            return {
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": result,
                **({"is_error": True} if is_error else {}),
            }

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(run, blocks))  # keeps the order of the tool_use blocks

    def ask(self, question: str) -> str:
        """Answer one question. On an API error the conversation is rolled back to
        before the question, so the agent stays usable."""
        start = len(self.messages)
        try:
            return self._ask(question)
        except Exception:
            del self.messages[start:]
            raise

    def _ask(self, question: str) -> str:
        # The time goes in the user turn, not the system prompt, so the cached prefix holds.
        now = datetime.now(ZoneInfo("Europe/London"))
        self.messages.append(
            {"role": "user", "content": f"[Asked {now:%a %Y-%m-%d %H:%M %Z}]\n{question}"}
        )
        for _ in range(MAX_STEPS):
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=self.messages,
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"},
                # On a safety decline, the API reruns the request on a fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            # Append the full content (thinking + tool_use blocks), never just the text.
            self.messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "refusal":
                return "The model declined to answer this request."
            if response.stop_reason == "pause_turn":
                continue
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason == "tool_use" and tool_uses:
                self.messages.append({"role": "user", "content": self._run_tools(tool_uses)})
                continue

            text = "\n".join(b.text for b in response.content if b.type == "text").strip()
            if response.stop_reason == "max_tokens":
                text += "\n\n[answer cut off at the output limit]"
            return text

        return f"[stopped after {MAX_STEPS} steps without a final answer]"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("question", nargs="*", help="ask one question and exit; omit for a chat")
    p.add_argument("--model", default=MODEL)
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    args = p.parse_args(argv)

    agent = GBPowerAgent(model=args.model, effort=args.effort)

    def answer(q: str) -> bool:
        try:
            print(agent.ask(q), flush=True)
            return True
        except anthropic.AuthenticationError:
            _stderr("No valid credentials: run `ant auth login` or set ANTHROPIC_API_KEY.")
        except anthropic.RateLimitError:
            _stderr("Rate limited after retries; try again shortly.")
        except anthropic.APIConnectionError:
            _stderr("Could not reach the Claude API; check your network.")
        except anthropic.APIStatusError as e:
            _stderr(f"Claude API error {e.status_code}: {e.message}")
        return False

    if args.question:
        return 0 if answer(" ".join(args.question)) else 1

    _stderr("GB power agent. Ask a question; Ctrl-D to quit.")
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if q:
            print()
            answer(q)


if __name__ == "__main__":
    sys.exit(main())
