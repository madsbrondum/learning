"""Smoke tests against the real APIs. Run: pytest -m live"""

from datetime import date, timedelta

import pytest

import gbpower as gb

pytestmark = pytest.mark.live

D = (date.today() - timedelta(days=3)).isoformat()


@pytest.mark.parametrize(
    "fn, args",
    [
        (gb.day_ahead_prices, (D, D)),
        (gb.imbalance_prices, (D, D)),
        (gb.market_index_prices, (D, (date.fromisoformat(D) + timedelta(days=1)).isoformat())),
        (gb.bm_activations, (f"{D}T12:00Z", f"{D}T13:00Z")),
        (lambda d: gb.bm_accepted_stack(d, periods=[34]), (D,)),
        (gb.balancing_services_adjustments, (D, (date.fromisoformat(D) + timedelta(days=1)).isoformat())),
        (gb.ancillary_auction_results, (D, D)),
        (gb.capacity_market_clearing_prices, ()),
    ],
)
def test_returns_rows(fn, args):
    assert len(fn(*args)) > 0
