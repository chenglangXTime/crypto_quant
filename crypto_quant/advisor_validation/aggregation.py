"""Causal completed-bar views and calendar schedules for advisor replay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Literal, Mapping, Sequence
from zoneinfo import ZoneInfo

from crypto_quant.advisor_validation.contracts import DECISION_HOURS_SHANGHAI
from crypto_quant.advisor_validation.errors import (
    DataFailureCode,
    ValidationError,
)
from crypto_quant.data.models import KlineData


Interval = Literal["1h", "4h", "1d"]
_ONE_HOUR = timedelta(hours=1)
_SHANGHAI = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class WindowEligibility:
    """Calendar half-year boundaries and explicit scoring eligibility."""

    label: str
    start: datetime
    end: datetime
    eligible: bool
    reason_code: str


def aggregate_completed(
    bars_1h: Sequence[KlineData],
    *,
    interval: Literal["4h", "1d"],
    visible_through: datetime,
) -> tuple[KlineData, ...]:
    """Aggregate only complete UTC-aligned buckets closed by the visibility bound."""
    _require_utc(visible_through)
    bucket_hours = 4 if interval == "4h" else 24
    groups: dict[datetime, list[KlineData]] = {}
    for row in bars_1h:
        _require_utc(row.timestamp)
        if row.interval != "1h" or row.timestamp + _ONE_HOUR > visible_through:
            continue
        bucket_start = _bucket_start(row.timestamp, interval)
        groups.setdefault(bucket_start, []).append(row)

    aggregated: list[KlineData] = []
    for bucket_start, rows in sorted(groups.items()):
        ordered = sorted(rows, key=lambda item: item.timestamp)
        expected = tuple(
            bucket_start + timedelta(hours=index) for index in range(bucket_hours)
        )
        if (
            len(ordered) != bucket_hours
            or tuple(row.timestamp for row in ordered) != expected
            or bucket_start + timedelta(hours=bucket_hours) > visible_through
        ):
            continue
        first = ordered[0]
        aggregated.append(
            KlineData(
                timestamp=bucket_start,
                symbol=first.symbol,
                exchange=first.exchange,
                interval=interval,
                open=first.open,
                high=max(row.high for row in ordered),
                low=min(row.low for row in ordered),
                close=ordered[-1].close,
                volume=sum((row.volume for row in ordered), Decimal("0")),
                bid_ask_spread=max(row.bid_ask_spread for row in ordered),
            )
        )
    return tuple(aggregated)


class HistoricalView:
    """Indexed 1h history with a hard strategy visibility boundary."""

    def __init__(
        self,
        bars_by_symbol: Mapping[str, Sequence[KlineData]],
        *,
        visible_through: datetime | None = None,
    ) -> None:
        if visible_through is not None:
            _require_utc(visible_through)
        self.visible_through = visible_through
        self._bars = {
            symbol: tuple(sorted(rows, key=lambda item: item.timestamp))
            for symbol, rows in bars_by_symbol.items()
        }
        self._index = {
            symbol: {row.timestamp: row for row in rows}
            for symbol, rows in self._bars.items()
        }

    def completed_series(
        self,
        symbol: str,
        interval: Interval,
        decision_at: datetime,
    ) -> tuple[KlineData, ...]:
        """Return no candle whose close is later than the decision time."""
        _require_utc(decision_at)
        if self.visible_through is not None and decision_at > self.visible_through:
            raise ValidationError(DataFailureCode.FUTURE_ACCESS, {"symbol": symbol})
        bars = self._bars.get(symbol, ())
        if interval == "1h":
            return tuple(row for row in bars if row.timestamp + _ONE_HOUR <= decision_at)
        return aggregate_completed(
            bars,
            interval=interval,
            visible_through=decision_at,
        )

    def bar_at(self, symbol: str, open_time: datetime) -> KlineData | None:
        """Read a strategy-visible 1h bar or reject a future access."""
        _require_utc(open_time)
        if (
            self.visible_through is None
            or open_time + _ONE_HOUR > self.visible_through
        ):
            raise ValidationError(DataFailureCode.FUTURE_ACCESS, {"symbol": symbol})
        return self._index.get(symbol, {}).get(open_time)

    def eligible_fill_bar(
        self,
        symbol: str,
        decision_at: datetime,
    ) -> KlineData | None:
        """Return only the 1h bar opening exactly one hour after a decision."""
        _require_utc(decision_at)
        return self._index.get(symbol, {}).get(decision_at + _ONE_HOUR)


def decision_times(start: datetime, cutoff: datetime) -> tuple[datetime, ...]:
    """Return the six approved daily Shanghai decisions as UTC instants."""
    return _local_schedule_times(
        start,
        cutoff,
        hours=DECISION_HOURS_SHANGHAI,
    )


def daily_nav_times(start: datetime, cutoff: datetime) -> tuple[datetime, ...]:
    """Return daily 08:00 Asia/Shanghai NAV sample instants in UTC."""
    return _local_schedule_times(start, cutoff, hours=(8,))


def calendar_half_years(
    start: datetime,
    cutoff: datetime,
    *,
    warmup: timedelta = timedelta(days=35),
) -> tuple[WindowEligibility, ...]:
    """Report every overlapping Shanghai calendar half-year and eligibility."""
    _require_utc(start)
    _require_utc(cutoff)
    if start >= cutoff:
        return ()
    local_start = start.astimezone(_SHANGHAI)
    local_cutoff = cutoff.astimezone(_SHANGHAI)
    windows: list[WindowEligibility] = []
    for year in range(local_start.year, local_cutoff.year + 1):
        for half, start_month, end_year, end_month in (
            ("H1", 1, year, 7),
            ("H2", 7, year + 1, 1),
        ):
            window_start_local = datetime(year, start_month, 1, tzinfo=_SHANGHAI)
            window_end_local = datetime(end_year, end_month, 1, tzinfo=_SHANGHAI)
            window_start = window_start_local.astimezone(timezone.utc)
            window_end = window_end_local.astimezone(timezone.utc)
            if window_end <= start or window_start >= cutoff:
                continue
            if window_end > cutoff:
                eligible = False
                reason = "incomplete_coverage"
            elif window_start - warmup < start:
                eligible = False
                reason = "insufficient_warmup"
            else:
                eligible = True
                reason = "eligible"
            windows.append(
                WindowEligibility(
                    label=f"{year}-{half}",
                    start=window_start,
                    end=window_end,
                    eligible=eligible,
                    reason_code=reason,
                )
            )
    return tuple(windows)


def _bucket_start(
    timestamp: datetime,
    interval: Literal["4h", "1d"],
) -> datetime:
    if interval == "4h":
        return timestamp.replace(
            hour=timestamp.hour - timestamp.hour % 4,
            minute=0,
            second=0,
            microsecond=0,
        )
    return timestamp.replace(hour=0, minute=0, second=0, microsecond=0)


def _local_schedule_times(
    start: datetime,
    cutoff: datetime,
    *,
    hours: Sequence[int],
) -> tuple[datetime, ...]:
    _require_utc(start)
    _require_utc(cutoff)
    if start >= cutoff:
        return ()
    first_date = start.astimezone(_SHANGHAI).date()
    last_date = (cutoff - timedelta(microseconds=1)).astimezone(_SHANGHAI).date()
    result: list[datetime] = []
    current: date = first_date
    while current <= last_date:
        for hour in hours:
            local = datetime.combine(current, time(hour), tzinfo=_SHANGHAI)
            instant = local.astimezone(timezone.utc)
            if start <= instant < cutoff:
                result.append(instant)
        current += timedelta(days=1)
    return tuple(sorted(result))


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)

