from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from crypto_quant.advisor_validation.aggregation import (
    HistoricalView,
    aggregate_completed,
    calendar_half_years,
    daily_nav_times,
    decision_times,
)
from crypto_quant.data.models import KlineData


UTC = timezone.utc
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _bars(start: datetime, count: int, symbol: str = "BTC/USDT") -> tuple[KlineData, ...]:
    return tuple(
        KlineData(
            timestamp=start + timedelta(hours=index),
            symbol=symbol,
            exchange="BINANCE_DATA",
            interval="1h",
            open=Decimal("100") + index,
            high=Decimal("103") + index,
            low=Decimal("98") + index,
            close=Decimal("101") + index,
            volume=Decimal("10") + index,
        )
        for index in range(count)
    )


def test_aggregate_completed_uses_utc_boundaries_and_ohlcv_rules() -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = _bars(start, 24)

    bars_4h = aggregate_completed(
        bars,
        interval="4h",
        visible_through=start + timedelta(days=1),
    )
    bars_1d = aggregate_completed(
        bars,
        interval="1d",
        visible_through=start + timedelta(days=1),
    )

    assert len(bars_4h) == 6
    assert len(bars_1d) == 1
    assert bars_4h[0].timestamp == start
    assert bars_4h[0].open == Decimal("100")
    assert bars_4h[0].high == Decimal("106")
    assert bars_4h[0].low == Decimal("98")
    assert bars_4h[0].close == Decimal("104")
    assert bars_4h[0].volume == Decimal("46")
    assert bars_1d[0].timestamp.hour == 0
    assert bars_1d[0].close == Decimal("124")


def test_incomplete_or_not_yet_closed_buckets_are_omitted() -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = _bars(start, 24)

    assert aggregate_completed(
        bars[:3], interval="4h", visible_through=start + timedelta(hours=4)
    ) == ()
    assert aggregate_completed(
        bars[:23], interval="1d", visible_through=start + timedelta(days=1)
    ) == ()
    view = HistoricalView({"BTC/USDT": bars})
    assert view.completed_series("BTC/USDT", "1h", start) == ()
    assert view.completed_series(
        "BTC/USDT", "1h", start + timedelta(hours=1)
    ) == (bars[0],)


def test_shanghai_decision_and_daily_nav_schedules_map_to_utc() -> None:
    local_start = datetime(2025, 1, 2, tzinfo=SHANGHAI)
    start = local_start.astimezone(UTC)
    cutoff = (local_start + timedelta(days=1)).astimezone(UTC)

    assert decision_times(start, cutoff) == (
        datetime(2025, 1, 1, 16, tzinfo=UTC),
        datetime(2025, 1, 1, 20, tzinfo=UTC),
        datetime(2025, 1, 2, 0, tzinfo=UTC),
        datetime(2025, 1, 2, 4, tzinfo=UTC),
        datetime(2025, 1, 2, 8, tzinfo=UTC),
        datetime(2025, 1, 2, 12, tzinfo=UTC),
    )
    assert daily_nav_times(start, cutoff) == (
        datetime(2025, 1, 2, 0, tzinfo=UTC),
    )


def test_calendar_half_years_report_warmup_and_coverage_eligibility() -> None:
    start = datetime(2018, 12, 31, 16, tzinfo=UTC)
    cutoff = datetime(2019, 12, 31, 16, tzinfo=UTC)

    windows = calendar_half_years(start, cutoff)

    assert [(window.label, window.eligible, window.reason_code) for window in windows] == [
        ("2019-H1", False, "insufficient_warmup"),
        ("2019-H2", True, "eligible"),
    ]
    assert windows[0].start == start
    assert windows[0].end == datetime(2019, 6, 30, 16, tzinfo=UTC)

