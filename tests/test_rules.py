from __future__ import annotations

import unittest
from decimal import Decimal

from crypto_quant.enums import Side
from crypto_quant.execution.models import Order, OrderType
from crypto_quant.execution.rules import SymbolRules, floor_to_step


class RulesTests(unittest.TestCase):
    def test_floor_to_step_rounds_down(self) -> None:
        self.assertEqual(floor_to_step(Decimal("0.123456"), Decimal("0.001")), Decimal("0.123"))

    def test_symbol_rules_parse_exchange_info_filters(self) -> None:
        rules = SymbolRules.from_exchange_info(
            {
                "symbol": "BTCUSDT",
                "filters": [
                    {"filterType": "LOT_SIZE", "minQty": "0.00001000", "maxQty": "100", "stepSize": "0.00001000"},
                    {"filterType": "PRICE_FILTER", "minPrice": "0.01000000", "maxPrice": "1000000", "tickSize": "0.01000000"},
                    {"filterType": "MIN_NOTIONAL", "minNotional": "5.00000000"},
                ],
            }
        )

        self.assertEqual(rules.quantity_step, Decimal("0.00001000"))
        self.assertEqual(rules.min_notional, Decimal("5.00000000"))

    def test_rules_normalize_and_reject_min_notional(self) -> None:
        rules = SymbolRules(
            "BTCUSDT",
            min_quantity=Decimal("0.00001"),
            quantity_step=Decimal("0.00001"),
            min_notional=Decimal("5"),
        )
        order = Order("s1", "BTC/USDT", Side.BUY, Decimal("0.000019"), OrderType.MARKET, price=Decimal("100000"))

        rules.normalize_order(order)
        errors = rules.validate_order(order, reference_price=Decimal("100000"))

        self.assertEqual(order.quantity, Decimal("0.00001"))
        self.assertIn("below minNotional", "; ".join(errors))


if __name__ == "__main__":
    unittest.main()

