"""Binance market data gateway using CCXT Pro when available."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import AsyncIterator

from crypto_quant.data.base import BaseDataGateway
from crypto_quant.data.models import KlineData, TickData


class BinanceDataGateway(BaseDataGateway):
    """Binance spot or futures gateway backed by CCXT Pro WebSocket streams."""

    def __init__(self, *, market_type: str = "spot") -> None:
        self.market_type = market_type

    async def stream_ticks(self, symbols: list[str]) -> AsyncIterator[TickData]:
        """Stream Binance ticker updates.

        Args:
            symbols: Symbols to subscribe to.

        Yields:
            Normalized tick updates.
        """
        ccxtpro = self._load_ccxt_pro()
        exchange = ccxtpro.binance({"options": {"defaultType": self.market_type}})
        try:
            while True:
                ticker = await exchange.watch_tickers(symbols)
                for symbol, row in ticker.items():
                    last = Decimal(str(row["last"]))
                    bid = Decimal(str(row.get("bid") or last))
                    ask = Decimal(str(row.get("ask") or last))
                    yield TickData(
                        timestamp=datetime.utcfromtimestamp(row["timestamp"] / 1000),
                        symbol=symbol,
                        exchange="BINANCE",
                        last_price=last,
                        bid_price=bid,
                        ask_price=ask,
                        volume=Decimal(str(row.get("baseVolume") or "0")),
                    )
        finally:
            await exchange.close()

    async def stream_bars(self, symbols: list[str], interval: str) -> AsyncIterator[KlineData]:
        """Stream Binance OHLCV bars.

        Args:
            symbols: Symbols to subscribe to.
            interval: Bar interval.

        Yields:
            Normalized bars.
        """
        ccxtpro = self._load_ccxt_pro()
        exchange = ccxtpro.binance({"options": {"defaultType": self.market_type}})
        try:
            while True:
                for symbol in symbols:
                    rows = await exchange.watch_ohlcv(symbol, interval)
                    if rows:
                        ts, open_, high, low, close, volume = rows[-1]
                        yield KlineData(
                            timestamp=datetime.utcfromtimestamp(ts / 1000),
                            symbol=symbol,
                            exchange="BINANCE",
                            interval=interval,
                            open=Decimal(str(open_)),
                            high=Decimal(str(high)),
                            low=Decimal(str(low)),
                            close=Decimal(str(close)),
                            volume=Decimal(str(volume)),
                        )
        finally:
            await exchange.close()

    async def download_historical(
        self,
        symbol: str,
        interval: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[KlineData]:
        """Download Binance OHLCV data using REST via CCXT.

        Args:
            symbol: Trading pair.
            interval: Bar interval.
            start: Optional inclusive start timestamp.
            end: Optional exclusive end timestamp.

        Returns:
            Historical bars.
        """
        import ccxt

        exchange = ccxt.binance({"options": {"defaultType": self.market_type}})
        since = int(start.timestamp() * 1000) if start else None
        rows = exchange.fetch_ohlcv(symbol, timeframe=interval, since=since, limit=1000)
        bars = [
            KlineData(
                timestamp=datetime.utcfromtimestamp(row[0] / 1000),
                symbol=symbol,
                exchange="BINANCE",
                interval=interval,
                open=Decimal(str(row[1])),
                high=Decimal(str(row[2])),
                low=Decimal(str(row[3])),
                close=Decimal(str(row[4])),
                volume=Decimal(str(row[5])),
            )
            for row in rows
        ]
        if end is not None:
            bars = [bar for bar in bars if bar.timestamp < end]
        return bars

    def _load_ccxt_pro(self) -> object:
        try:
            import ccxt.pro as ccxtpro
        except ModuleNotFoundError as exc:
            raise RuntimeError("Binance live streams require ccxt.pro.") from exc
        return ccxtpro

