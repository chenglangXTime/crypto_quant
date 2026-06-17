from __future__ import annotations

import unittest
from decimal import Decimal

from crypto_quant.data.rest import BinanceSpotMarketData, CoinGeckoMarketData, CompositeMarketDataService, to_binance_symbol


class FakeHttp:
    async def get_json(self, url: str, headers: dict[str, str] | None = None) -> object:
        if "ticker/24hr" in url:
            return {
                "closeTime": 1735689600000,
                "lastPrice": "100.5",
                "volume": "10",
                "quoteVolume": "1000",
                "priceChangePercent": "1.25",
            }
        if "bookTicker" in url:
            return {"bidPrice": "100.4", "askPrice": "100.6"}
        if "klines" in url:
            return [[1735689600000, "99", "101", "98", "100", "12"]]
        raise AssertionError(url)


class FailingBinance(BinanceSpotMarketData):
    async def snapshot(self, symbol: str):
        raise RuntimeError("primary down")


class FakeCoinGeckoHttp:
    async def get_json(self, url: str, headers: dict[str, str] | None = None) -> object:
        if "/ohlc" in url:
            return [
                [1735689600000, 100, 101, 99, 100],
                [1735693200000, 100, 102, 98, 101],
            ]
        return {
            "bitcoin": {
                "usd": 101,
                "usd_24h_vol": 1000,
                "usd_24h_change": 2,
                "last_updated_at": 1735689600,
            }
        }


class RestMarketTests(unittest.TestCase):
    def test_binance_symbol_format(self) -> None:
        self.assertEqual(to_binance_symbol("BTC/USDT"), "BTCUSDT")

    def test_snapshot_parses_decimal_fields(self) -> None:
        market = BinanceSpotMarketData(http=FakeHttp())  # type: ignore[arg-type]

        import asyncio

        snapshot = asyncio.run(market.snapshot("BTC/USDT"))

        self.assertEqual(snapshot.last_price, Decimal("100.5"))
        self.assertEqual(snapshot.spread, Decimal("0.2"))

    def test_klines_parse_to_internal_bars(self) -> None:
        market = BinanceSpotMarketData(http=FakeHttp())  # type: ignore[arg-type]

        import asyncio

        bars = asyncio.run(market.klines("BTC/USDT", "1h", 1))

        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0].close, Decimal("100"))

    def test_composite_falls_back_to_coingecko_snapshot(self) -> None:
        service = CompositeMarketDataService(
            FailingBinance(),
            coingecko=CoinGeckoMarketData(http=FakeCoinGeckoHttp()),  # type: ignore[arg-type]
        )

        import asyncio

        snapshot = asyncio.run(service.snapshot("BTC/USDT"))

        self.assertEqual(snapshot.exchange, "COINGECKO")
        self.assertEqual(snapshot.last_price, Decimal("101"))

    def test_composite_falls_back_to_coingecko_klines(self) -> None:
        service = CompositeMarketDataService(
            FailingBinance(),
            coingecko=CoinGeckoMarketData(http=FakeCoinGeckoHttp()),  # type: ignore[arg-type]
        )

        import asyncio

        bars = asyncio.run(service.klines("BTC/USDT", "1h", 2))

        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[-1].exchange, "COINGECKO")


if __name__ == "__main__":
    unittest.main()
