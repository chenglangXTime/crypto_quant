"""Normalized internal market data models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any


def parse_timestamp(value: str | datetime) -> datetime:
    """Parse a timestamp into a timezone-aware UTC datetime.

    Args:
        value: ISO-8601 string or datetime.

    Returns:
        UTC-aware datetime.
    """
    if isinstance(value, datetime):
        ts = value
    else:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class TickData:
    """Normalized tick event."""

    timestamp: datetime
    symbol: str
    exchange: str
    last_price: Decimal
    bid_price: Decimal
    ask_price: Decimal
    volume: Decimal

    @classmethod
    def from_mapping(cls, row: dict[str, Any]) -> "TickData":
        """Create tick data from an exchange or CSV mapping.

        Args:
            row: Mapping containing normalized tick fields.

        Returns:
            Normalized tick data.
        """
        return cls(
            timestamp=parse_timestamp(row["timestamp"]),
            symbol=str(row["symbol"]),
            exchange=str(row.get("exchange", "LOCAL")),
            last_price=Decimal(str(row["last_price"])),
            bid_price=Decimal(str(row["bid_price"])),
            ask_price=Decimal(str(row["ask_price"])),
            volume=Decimal(str(row.get("volume", "0"))),
        )


@dataclass(frozen=True, slots=True)
class KlineData:
    """Normalized OHLCV bar event."""

    timestamp: datetime
    symbol: str
    exchange: str
    interval: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    bid_ask_spread: Decimal = Decimal("0")

    @classmethod
    def from_mapping(
        cls,
        row: dict[str, Any],
        *,
        default_symbol: str = "",
        default_exchange: str = "LOCAL",
        default_interval: str = "1h",
    ) -> "KlineData":
        """Create bar data from an exchange or CSV mapping.

        Args:
            row: Mapping containing OHLCV fields.
            default_symbol: Symbol used when the row omits `symbol`.
            default_exchange: Exchange used when the row omits `exchange`.
            default_interval: Interval used when the row omits `interval`.

        Returns:
            Normalized OHLCV bar.
        """
        return cls(
            timestamp=parse_timestamp(row["timestamp"]),
            symbol=str(row.get("symbol", default_symbol)),
            exchange=str(row.get("exchange", default_exchange)),
            interval=str(row.get("interval", default_interval)),
            open=Decimal(str(row["open"])),
            high=Decimal(str(row["high"])),
            low=Decimal(str(row["low"])),
            close=Decimal(str(row["close"])),
            volume=Decimal(str(row.get("volume", "0"))),
            bid_ask_spread=Decimal(str(row.get("bid_ask_spread", "0"))),
        )

