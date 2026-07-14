from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum

from crypto_quant.advisor.config import DataQualityConfig
from crypto_quant.data.models import KlineData


class QualityStatus(Enum):
    GOOD = "good"
    STALE = "stale"
    CONFLICTED = "conflicted"
    INSUFFICIENT = "insufficient"


@dataclass(frozen=True, slots=True)
class MarketSeries:
    symbol: str
    interval: str
    bars: tuple[KlineData, ...]
    status: QualityStatus
    issue_codes: tuple[str, ...]
    source: str
    source_timestamp: datetime | None

    @property
    def latest_price(self) -> Decimal | None:
        return self.bars[-1].close if self.bars else None

    @property
    def allows_increase(self) -> bool:
        return self.status is QualityStatus.GOOD


class MarketDataValidator:
    def __init__(self, config: DataQualityConfig) -> None:
        self.config = config

    def validate(
        self,
        symbol: str,
        interval: str,
        bars: list[KlineData],
        *,
        now: datetime | None = None,
        extra_issue_codes: tuple[str, ...] = (),
    ) -> MarketSeries:
        current = self._as_utc(now or datetime.now(timezone.utc))
        ordered = tuple(sorted(bars, key=lambda item: self._as_utc(item.timestamp)))
        issues: list[str] = list(extra_issue_codes)
        required = self.config.required_bars[interval]

        if len(ordered) < required:
            issues.append("insufficient_bars")
        if any(item.symbol != symbol for item in ordered):
            issues.append("symbol_mismatch")
        if any(item.interval != interval for item in ordered):
            issues.append("interval_mismatch")

        timestamps = [self._as_utc(item.timestamp) for item in ordered]
        if len(timestamps) != len(set(timestamps)):
            issues.append("duplicate_timestamp")
        if any(item.timestamp.tzinfo is None for item in ordered):
            issues.append("naive_timestamp")
        if any(not self._valid_ohlcv(item) for item in ordered):
            issues.append("invalid_ohlc")
        expected_step = {
            "1h": timedelta(hours=1),
            "4h": timedelta(hours=4),
            "1d": timedelta(days=1),
        }[interval]
        if any(
            later - earlier > expected_step * 1.5
            for earlier, later in zip(timestamps, timestamps[1:])
        ):
            issues.append("interval_gap")
        if any(timestamp > current for timestamp in timestamps):
            issues.append("future_timestamp")

        latest = ordered[-1].timestamp if ordered else None
        max_age = timedelta(minutes=self.config.max_age_minutes[interval])
        if latest is not None and current - self._as_utc(latest) > max_age:
            issues.append("stale")

        if "insufficient_bars" in issues:
            status = QualityStatus.INSUFFICIENT
        elif any(
            code in issues
            for code in (
                "symbol_mismatch",
                "interval_mismatch",
                "duplicate_timestamp",
                "naive_timestamp",
                "invalid_ohlc",
                "interval_gap",
                "future_timestamp",
            )
        ):
            status = QualityStatus.CONFLICTED
        elif "stale" in issues:
            status = QualityStatus.STALE
        else:
            status = QualityStatus.GOOD

        source = ordered[-1].exchange if ordered else "UNKNOWN"
        return MarketSeries(symbol, interval, ordered, status, tuple(issues), source, latest)

    def apply_reference_price(
        self,
        series: MarketSeries,
        reference_price: Decimal | None,
    ) -> MarketSeries:
        latest = series.latest_price
        invalid_issues: list[str] = []
        if latest is not None and not latest.is_finite():
            invalid_issues.append("invalid_latest_price")
        if reference_price is not None and not reference_price.is_finite():
            invalid_issues.append("invalid_reference_price")
        if invalid_issues:
            issues = tuple(
                dict.fromkeys((*series.issue_codes, *invalid_issues))
            )
            return replace(
                series,
                status=QualityStatus.CONFLICTED,
                issue_codes=issues,
            )
        if reference_price is None:
            issues = tuple(
                dict.fromkeys((*series.issue_codes, "cross_check_unavailable"))
            )
            return replace(series, issue_codes=issues)
        if latest is None or latest <= 0:
            return series
        deviation = abs(reference_price - latest) / latest
        if deviation <= self.config.max_cross_source_deviation_pct:
            return series
        issues = tuple(dict.fromkeys((*series.issue_codes, "cross_source_deviation")))
        return replace(
            series,
            status=QualityStatus.CONFLICTED,
            issue_codes=issues,
        )

    @staticmethod
    def _valid_ohlcv(bar: KlineData) -> bool:
        prices = (bar.open, bar.high, bar.low, bar.close)
        values = (*prices, bar.volume)
        return (
            all(value.is_finite() for value in values)
            and all(value > 0 for value in prices)
            and bar.high >= max(bar.open, bar.close)
            and bar.low <= min(bar.open, bar.close)
            and bar.high >= bar.low
            and bar.volume >= 0
        )

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
