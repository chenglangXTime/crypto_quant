"""Abstract market data gateway contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import AsyncIterator

from crypto_quant.data.models import KlineData, TickData


class BaseDataGateway(ABC):
    """Base class for real-time and historical market data gateways."""

    @abstractmethod
    async def stream_ticks(self, symbols: list[str]) -> AsyncIterator[TickData]:
        """Stream normalized tick data.

        Args:
            symbols: Symbols to subscribe to.

        Yields:
            Normalized tick data in chronological order.
        """

    @abstractmethod
    async def stream_bars(self, symbols: list[str], interval: str) -> AsyncIterator[KlineData]:
        """Stream normalized OHLCV bars.

        Args:
            symbols: Symbols to subscribe to.
            interval: Bar interval, such as `1h`.

        Yields:
            Normalized bars in chronological order.
        """

    @abstractmethod
    async def download_historical(
        self,
        symbol: str,
        interval: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[KlineData]:
        """Download historical OHLCV data.

        Args:
            symbol: Trading pair.
            interval: Bar interval.
            start: Optional inclusive start timestamp.
            end: Optional exclusive end timestamp.

        Returns:
            Chronologically sorted bars.
        """

