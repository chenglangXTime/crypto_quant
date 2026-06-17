"""Local CSV and Parquet replay gateway for deterministic backtests."""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import AsyncIterator

from crypto_quant.data.base import BaseDataGateway
from crypto_quant.data.models import KlineData, TickData


class LocalReplayDataGateway(BaseDataGateway):
    """Replay local OHLCV files as an asynchronous market data stream."""

    def __init__(
        self,
        path: str | Path,
        *,
        symbol: str,
        exchange: str = "LOCAL",
        interval: str = "1h",
        replay_delay_seconds: float = 0.0,
    ) -> None:
        self.path = Path(path)
        self.symbol = symbol
        self.exchange = exchange
        self.interval = interval
        self.replay_delay_seconds = replay_delay_seconds
        self._bars: list[KlineData] | None = None

    async def stream_ticks(self, symbols: list[str]) -> AsyncIterator[TickData]:
        """Stream synthetic ticks derived from local bars.

        Args:
            symbols: Symbols to replay.

        Yields:
            Tick data generated from each bar close.
        """
        async for bar in self.stream_bars(symbols, self.interval):
            spread = bar.bid_ask_spread
            half_spread = spread / Decimal("2")
            yield TickData(
                timestamp=bar.timestamp,
                symbol=bar.symbol,
                exchange=bar.exchange,
                last_price=bar.close,
                bid_price=bar.close - half_spread,
                ask_price=bar.close + half_spread,
                volume=bar.volume,
            )

    async def stream_bars(self, symbols: list[str], interval: str) -> AsyncIterator[KlineData]:
        """Stream local bars in chronological order.

        Args:
            symbols: Symbols to replay.
            interval: Required interval.

        Yields:
            Matching bars sorted by timestamp.
        """
        symbol_set = set(symbols)
        for bar in self._load_bars():
            if bar.symbol in symbol_set and bar.interval == interval:
                if self.replay_delay_seconds > 0:
                    await asyncio.sleep(self.replay_delay_seconds)
                yield bar

    async def download_historical(
        self,
        symbol: str,
        interval: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[KlineData]:
        """Return historical bars from the local data file.

        Args:
            symbol: Trading pair.
            interval: Bar interval.
            start: Optional inclusive start timestamp.
            end: Optional exclusive end timestamp.

        Returns:
            Filtered and sorted bars.
        """
        bars = [bar for bar in self._load_bars() if bar.symbol == symbol and bar.interval == interval]
        if start is not None:
            bars = [bar for bar in bars if bar.timestamp >= start]
        if end is not None:
            bars = [bar for bar in bars if bar.timestamp < end]
        return bars

    def _load_bars(self) -> list[KlineData]:
        if self._bars is None:
            if not self.path.exists():
                raise FileNotFoundError(f"Market data file not found: {self.path}")
            if self.path.suffix.lower() == ".parquet":
                self._bars = self._load_parquet()
            else:
                self._bars = self._load_csv()
        return self._bars

    def _load_csv(self) -> list[KlineData]:
        with self.path.open("r", newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        bars = [
            KlineData.from_mapping(
                row,
                default_symbol=self.symbol,
                default_exchange=self.exchange,
                default_interval=self.interval,
            )
            for row in rows
        ]
        return sorted(bars, key=lambda item: item.timestamp)

    def _load_parquet(self) -> list[KlineData]:
        try:
            import pandas as pd
        except ModuleNotFoundError as exc:
            raise RuntimeError("Parquet replay requires pandas to be installed.") from exc
        frame = pd.read_parquet(self.path)
        rows = frame.to_dict(orient="records")
        bars = [
            KlineData.from_mapping(
                row,
                default_symbol=self.symbol,
                default_exchange=self.exchange,
                default_interval=self.interval,
            )
            for row in rows
        ]
        return sorted(bars, key=lambda item: item.timestamp)

