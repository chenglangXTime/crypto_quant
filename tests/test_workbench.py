from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from crypto_quant.config import TradingSystemConfig
from crypto_quant.data.models import KlineData
from crypto_quant.data.rest import MarketSnapshot
from crypto_quant.enums import Side
from crypto_quant.trading.paper import PaperStateStore
from crypto_quant.trading.workbench import TradingWorkbench


class FakeMarketData:
    def __init__(self, close: Decimal = Decimal("125")) -> None:
        self.close = close

    async def snapshot(self, symbol: str) -> MarketSnapshot:
        return MarketSnapshot(
            timestamp=datetime(2025, 1, 2, tzinfo=timezone.utc),
            symbol=symbol,
            exchange="FAKE",
            last_price=self.close,
            bid_price=self.close - Decimal("0.1"),
            ask_price=self.close + Decimal("0.1"),
            volume_24h=Decimal("100"),
            quote_volume_24h=Decimal("10000"),
            price_change_pct_24h=Decimal("1"),
            source="fake",
        )

    async def klines(self, symbol: str, interval: str, limit: int = 100) -> list[KlineData]:
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        bars = []
        for idx in range(limit - 1):
            price = Decimal("100") + Decimal(idx)
            bars.append(self._bar(symbol, interval, start + timedelta(hours=idx), price))
        bars.append(self._bar(symbol, interval, start + timedelta(hours=limit), self.close))
        return bars

    def _bar(self, symbol: str, interval: str, timestamp: datetime, price: Decimal) -> KlineData:
        return KlineData(
            timestamp=timestamp,
            symbol=symbol,
            exchange="FAKE",
            interval=interval,
            open=price,
            high=price + Decimal("1"),
            low=price - Decimal("1"),
            close=price,
            volume=Decimal("10"),
        )


class WorkbenchTests(unittest.TestCase):
    def test_signal_preview_detects_breakout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workbench = self._workbench(tmp, FakeMarketData(Decimal("140")))

            import asyncio

            preview = asyncio.run(
                workbench.signal_preview(
                    symbol="BTC/USDT",
                    interval="1h",
                    window=20,
                    target_quote=Decimal("100"),
                )
            )

            self.assertEqual(preview.side, Side.BUY)
            self.assertTrue(preview.risk_approved)

    def test_paper_rejects_short_spot_sell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workbench = self._workbench(tmp, FakeMarketData())

            import asyncio

            result = asyncio.run(
                workbench.paper_order(
                    symbol="BTC/USDT",
                    side=Side.SELL,
                    quantity=Decimal("1"),
                )
            )

            self.assertEqual(result["status"], "rejected")
            self.assertIn("cannot sell", result["reason"])

    def _workbench(self, tmp: str, market: FakeMarketData) -> TradingWorkbench:
        config = TradingSystemConfig.from_dict({})
        store = PaperStateStore(Path(tmp) / "paper.json")
        return TradingWorkbench(config, market_data=market, state_store=store)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()

