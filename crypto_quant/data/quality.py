"""Market data quality checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from statistics import mean, pstdev

from crypto_quant.data.models import KlineData


@dataclass(frozen=True, slots=True)
class DataQualityReport:
    """Quality check result for a market data event."""

    is_stale: bool
    has_missing_bar: bool
    has_price_jump: bool
    message: str


class DataQualityChecker:
    """Detect stale feeds, missing bars, and anomalous price jumps."""

    def __init__(self, *, stale_after: timedelta, expected_interval: timedelta, sigma: float = 5.0) -> None:
        self.stale_after = stale_after
        self.expected_interval = expected_interval
        self.sigma = sigma
        self._last_timestamp: dict[str, object] = {}
        self._closes: dict[str, list[float]] = {}

    def validate_bar(self, bar: KlineData) -> DataQualityReport:
        """Validate an OHLCV bar.

        Args:
            bar: Bar to validate.

        Returns:
            Quality report with independent flags.
        """
        last_ts = self._last_timestamp.get(bar.symbol)
        missing = False
        stale = False
        messages: list[str] = []
        if last_ts is not None:
            gap = bar.timestamp - last_ts  # type: ignore[operator]
            missing = gap > self.expected_interval * 1.5
            stale = gap > self.stale_after
            if missing:
                messages.append(f"missing bar gap={gap}")
            if stale:
                messages.append(f"stale feed gap={gap}")
        jump = self._has_anomalous_jump(bar.symbol, bar.close)
        if jump:
            messages.append("price jump above sigma threshold")
        self._last_timestamp[bar.symbol] = bar.timestamp
        history = self._closes.setdefault(bar.symbol, [])
        history.append(float(bar.close))
        if len(history) > 256:
            del history[:-256]
        return DataQualityReport(stale, missing, jump, "; ".join(messages))

    def _has_anomalous_jump(self, symbol: str, close: Decimal) -> bool:
        history = self._closes.get(symbol, [])
        if len(history) < 20:
            return False
        avg = mean(history)
        std = pstdev(history)
        if std == 0:
            return False
        return abs(float(close) - avg) > self.sigma * std

