from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from crypto_quant.advisor.market_state import MarketStateEngine
from crypto_quant.advisor.signal_fusion import SignalFusionEngine
from crypto_quant.advisor_validation.aggregation import HistoricalView
from crypto_quant.advisor_validation.errors import (
    DataFailureCode,
    ValidationError,
)
from crypto_quant.data.models import KlineData


UTC = timezone.utc


def _bars(start: datetime, count: int) -> tuple[KlineData, ...]:
    return tuple(
        KlineData(
            timestamp=start + timedelta(hours=index),
            symbol="BTC/USDT",
            exchange="BINANCE_DATA",
            interval="1h",
            open=Decimal("100") + Decimal(index) / Decimal("100"),
            high=Decimal("102") + Decimal(index) / Decimal("100"),
            low=Decimal("99") + Decimal(index) / Decimal("100"),
            close=Decimal("101") + Decimal(index) / Decimal("100"),
            volume=Decimal("10"),
        )
        for index in range(count)
    )


def test_historical_view_raises_if_strategy_requests_future_bar() -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    decision_at = start + timedelta(hours=4)
    bars = _bars(start, 8)
    view = HistoricalView({"BTC/USDT": bars}, visible_through=decision_at)

    with pytest.raises(ValidationError) as caught:
        view.bar_at("BTC/USDT", decision_at + timedelta(hours=1))

    assert caught.value.code is DataFailureCode.FUTURE_ACCESS
    assert view.eligible_fill_bar("BTC/USDT", decision_at) == bars[5]


def test_future_sentinel_cannot_change_advice_at_decision_time() -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    decision_at = start + timedelta(days=35)
    completed = _bars(start, 35 * 24)
    sentinel = KlineData(
        timestamp=decision_at,
        symbol="BTC/USDT",
        exchange="BINANCE_DATA",
        interval="1h",
        open=Decimal("1"),
        high=Decimal("999999"),
        low=Decimal("1"),
        close=Decimal("999999"),
        volume=Decimal("999999"),
    )
    baseline_view = HistoricalView({"BTC/USDT": completed})
    sentinel_view = HistoricalView({"BTC/USDT": completed + (sentinel,)})

    baseline_series = {
        interval: baseline_view.completed_series("BTC/USDT", interval, decision_at)
        for interval in ("1h", "4h", "1d")
    }
    sentinel_series = {
        interval: sentinel_view.completed_series("BTC/USDT", interval, decision_at)
        for interval in ("1h", "4h", "1d")
    }
    assert sentinel_series == baseline_series

    engine = MarketStateEngine()
    baseline_state = engine.analyze(
        "BTC/USDT",
        list(baseline_series["1h"]),
        list(baseline_series["4h"]),
        list(baseline_series["1d"]),
    )
    sentinel_state = engine.analyze(
        "BTC/USDT",
        list(sentinel_series["1h"]),
        list(sentinel_series["4h"]),
        list(sentinel_series["1d"]),
    )
    fusion = SignalFusionEngine(max_position_pct=Decimal("0.35"))
    baseline_advice = fusion.generate_advice(
        "BTC/USDT",
        baseline_state,
        Decimal("0.10"),
        list(baseline_series["1h"]),
        list(baseline_series["4h"]),
        list(baseline_series["1d"]),
    )
    sentinel_advice = fusion.generate_advice(
        "BTC/USDT",
        sentinel_state,
        Decimal("0.10"),
        list(sentinel_series["1h"]),
        list(sentinel_series["4h"]),
        list(sentinel_series["1d"]),
    )

    assert sentinel_advice == baseline_advice

