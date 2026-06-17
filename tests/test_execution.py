from __future__ import annotations

import asyncio
import os
import unittest
from datetime import datetime, timezone
from decimal import Decimal

from crypto_quant.data.models import KlineData
from crypto_quant.enums import Side
from crypto_quant.execution.adapters import SimulatedExchangeAdapter
from crypto_quant.execution.algos import TWAPExecutionAlgorithm, VWAPExecutionAlgorithm
from crypto_quant.execution.binance_rest import BinanceSpotRestExchangeAdapter
from crypto_quant.execution.models import Order, OrderState, OrderType
from crypto_quant.execution.oms import OrderManagementSystem
from crypto_quant.execution.slippage import FeeSchedule, SlippageModel


class ExecutionTests(unittest.TestCase):
    def test_order_state_transitions_on_simulated_fill(self) -> None:
        adapter = SimulatedExchangeAdapter(SlippageModel(Decimal("0")), FeeSchedule())
        adapter.set_market_bar(
            KlineData(
                datetime(2025, 1, 1, tzinfo=timezone.utc),
                "BTC/USDT",
                "LOCAL",
                "1h",
                Decimal("100"),
                Decimal("101"),
                Decimal("99"),
                Decimal("100"),
                Decimal("10"),
            )
        )
        oms = OrderManagementSystem(adapter)
        order = oms.create_order(
            strategy_id="s1",
            symbol="BTC/USDT",
            side=Side.BUY,
            quantity=Decimal("1"),
            order_type=OrderType.MARKET,
        )

        fills = asyncio.run(oms.submit(order))

        self.assertEqual(len(fills), 1)
        self.assertEqual(order.state, OrderState.FILLED)

    def test_twap_slices_sum_to_parent_quantity(self) -> None:
        parent = Order("s1", "BTC/USDT", Side.BUY, Decimal("1"), OrderType.MARKET)

        children = TWAPExecutionAlgorithm(slices=3).slice_order(parent)

        self.assertEqual(sum((child.quantity for child in children), Decimal("0")), Decimal("1.00000000"))

    def test_vwap_slices_follow_volume_profile(self) -> None:
        parent = Order("s1", "BTC/USDT", Side.SELL, Decimal("10"), OrderType.MARKET)

        children = VWAPExecutionAlgorithm([Decimal("1"), Decimal("3"), Decimal("6")]).slice_order(parent)

        self.assertEqual(
            [child.quantity for child in children],
            [Decimal("1.00000000"), Decimal("3.00000000"), Decimal("6.00000000")],
        )

    def test_binance_test_order_uses_test_endpoint_and_normalizes_quantity(self) -> None:
        previous_key = os.environ.get("BINANCE_API_KEY")
        previous_secret = os.environ.get("BINANCE_API_SECRET")
        os.environ["BINANCE_API_KEY"] = "key"
        os.environ["BINANCE_API_SECRET"] = "secret"
        http = FakeBinanceHttp()
        adapter = BinanceSpotRestExchangeAdapter(dry_run=True, http=http)
        order = Order("s1", "BTC/USDT", Side.BUY, Decimal("0.123456"), OrderType.MARKET, price=Decimal("100"))

        try:
            asyncio.run(adapter.test_order(order))
            self.assertIn("/api/v3/order/test", http.last_url)
            self.assertEqual(order.quantity, Decimal("0.123"))
        finally:
            self._restore_env("BINANCE_API_KEY", previous_key)
            self._restore_env("BINANCE_API_SECRET", previous_secret)

    def _restore_env(self, key: str, value: str | None) -> None:
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class FakeBinanceHttp:
    def __init__(self) -> None:
        self.last_url = ""

    async def get_json(self, url: str, headers: dict[str, str] | None = None) -> object:
        return {
            "symbols": [
                {
                    "symbol": "BTCUSDT",
                    "filters": [
                        {
                            "filterType": "LOT_SIZE",
                            "minQty": "0.001",
                            "maxQty": "100",
                            "stepSize": "0.001",
                        },
                        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                        {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
                    ],
                }
            ]
        }

    async def request_json(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> object:
        self.last_url = url
        return {}


if __name__ == "__main__":
    unittest.main()
