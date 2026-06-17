from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from crypto_quant.enums import Side
from crypto_quant.execution.models import Order, OrderType
from crypto_quant.portfolio.portfolio import Portfolio
from crypto_quant.risk.manager import RiskLimits, RiskManager


def _limits() -> RiskLimits:
    return RiskLimits(
        max_position_abs=Decimal("1000"),
        max_position_nav_pct=Decimal("0.50"),
        max_daily_drawdown_pct=Decimal("0.05"),
        max_total_drawdown_pct=Decimal("0.10"),
        max_correlation=Decimal("0.80"),
        order_limit_per_minute=2,
    )


class RiskManagerTests(unittest.TestCase):
    def test_risk_rejects_position_size_over_abs_limit(self) -> None:
        portfolio = Portfolio(starting_cash=Decimal("10000"))
        risk = RiskManager(_limits())
        order = Order("s1", "BTC/USDT", Side.BUY, Decimal("1"), OrderType.MARKET, price=Decimal("2000"))

        decision = risk.check_order(order, portfolio)

        self.assertFalse(decision.approved)
        self.assertIn("absolute", decision.reason)

    def test_risk_order_frequency_throttle(self) -> None:
        portfolio = Portfolio(starting_cash=Decimal("10000"))
        risk = RiskManager(_limits())
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        order = Order("s1", "BTC/USDT", Side.BUY, Decimal("0.01"), OrderType.MARKET, price=Decimal("100"))

        risk.register_order(order, now)
        risk.register_order(order, now)
        decision = risk.check_order(order, portfolio, timestamp=now)

        self.assertFalse(decision.approved)
        self.assertIn("frequency", decision.reason)

    def test_drawdown_activates_kill_switch(self) -> None:
        risk = RiskManager(_limits())
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)

        self.assertTrue(risk.update_equity(Decimal("10000"), now).approved)
        decision = risk.update_equity(Decimal("8800"), now)

        self.assertFalse(decision.approved)
        self.assertTrue(risk.kill_switch_active)


if __name__ == "__main__":
    unittest.main()
