"""OKX WebSocket market data gateway using CCXT Pro when available."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import AsyncIterator

from crypto_quant.data.base import BaseDataGateway
from crypto_quant.data.models import KlineData, TickData


class OKXWebSocketDataGateway(BaseDataGateway):
    """OKX gateway for WebSocket market data streams."""

    async def stream_ticks(self, symbols: list[str]) -> AsyncIterator[TickData]:
        """Stream OKX ticker updates.

        Args:
            symbols: Symbols to subscribe to.

        Yields:
            Normalized tick updates.
        """
        ccxtpro = self._load_ccxt_pro()
        exchange = ccxtpro.okx()
        try:
            while True:
                ticker = await exchange.watch_tickers(symbols)
                for symbol, row in ticker.items():
                    last = Decimal(str(row["last"]))
                    yield TickData(
                        timestamp=datetime.utcfromtimestamp(row["timestamp"] / 1000),
                        symbol=symbol,
                        exchange="OKX",
                        last_price=last,
                        bid_price=Decimal(str(row.get("bid") or last)),
                        ask_price=Decimal(str(row.get("ask") or last)),
                        volume=Decimal(str(row.get("baseVolume") or "0")),
                    )
        finally:
            await exchange.close()

    async def stream_bars(self, symbols: list[str], interval: str) -> AsyncIterator[KlineData]:
        """Stream OKX OHLCV bars.

        Args:
            symbols: Symbols to subscribe to.
            interval: Bar interval.

        Yields:
            Normalized bars.
        """
        ccxtpro = self._load_ccxt_pro()
        exchange = ccxtpro.okx()
        try:
            while True:
                for symbol in symbols:
                    rows = await exchange.watch_ohlcv(symbol, interval)
                    if rows:
                        ts, open_, high, low, close, volume = rows[-1]
                        yield KlineData(
                            timestamp=datetime.utcfromtimestamp(ts / 1000),
                            symbol=symbol,
                            exchange="OKX",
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
        """Download OKX historical OHLCV data.

        Args:
            symbol: Trading pair.
            interval: Bar interval.
            start: Optional inclusive start timestamp.
            end: Optional exclusive end timestamp.

        Returns:
            Historical bars.
        """
        import ccxt

        exchange = ccxt.okx()
        since = int(start.timestamp() * 1000) if start else None
        rows = exchange.fetch_ohlcv(symbol, timeframe=interval, since=since, limit=1000)
        bars = [
            KlineData(
                timestamp=datetime.utcfromtimestamp(row[0] / 1000),
                symbol=symbol,
                exchange="OKX",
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
            raise RuntimeError("OKX live streams require ccxt.pro.") from exc
        return ccxtpro

