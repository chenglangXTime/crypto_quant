from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import cast

from crypto_quant.advisor.config import AdvisorRiskConfig, PortfolioPolicyConfig
from crypto_quant.advisor.data_quality import QualityStatus
from crypto_quant.advisor.market_state import (
    MarketState,
    MarketStateResult,
    VolatilityLevel,
)
from crypto_quant.advisor.risk_policy import RiskContext, RiskPolicy, return_correlation
from crypto_quant.advisor.signal_fusion import (
    AdviceAction,
    SignalFusionEngine,
    TradingAdvice,
)
from crypto_quant.data.models import KlineData


def increase(target: str = "0.25") -> TradingAdvice:
    return TradingAdvice(
        symbol="BTC/USDT",
        action=AdviceAction.INCREASE,
        confidence=Decimal("0.8"),
        target_position_pct=Decimal(target),
        reason="trend",
        trigger="4h and 1d uptrend",
        invalidation_conditions=["4h reversal"],
        valid_for_hours=72,
        risk_level="moderate",
        expected_scenarios=["trend continues"],
    )


def policy() -> RiskPolicy:
    return RiskPolicy(
        PortfolioPolicyConfig(Decimal("0.25"), Decimal("0.50")),
        AdvisorRiskConfig(Decimal("0.02"), Decimal("0.08"), Decimal("0.85")),
    )


def state_result(state: MarketState) -> MarketStateResult:
    return MarketStateResult(
        symbol="BTC/USDT",
        state=state,
        confidence=Decimal("0.8"),
        trend_direction="down",
        volatility=VolatilityLevel.EXTREME,
        volatility_pct=Decimal("0.08"),
        support_level=Decimal("90"),
        resistance_level=Decimal("110"),
        regime_duration_bars=5,
        data_quality="good",
    )


def test_stale_data_vetoes_increase() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.30"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.STALE,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.HOLD
    assert result.target_position_pct == Decimal("0.10")


def test_stale_data_uses_watch_when_there_is_no_position() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0"),
        total_crypto_pct=Decimal("0"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.STALE,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.WATCH
    assert result.target_position_pct == Decimal("0")


def test_drawdown_breaker_only_allows_reduction() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.20"),
        total_crypto_pct=Decimal("0.40"),
        daily_drawdown_pct=Decimal("0.03"),
        max_drawdown_pct=Decimal("0.03"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.REDUCE
    assert result.target_position_pct == Decimal("0.10")


def test_total_crypto_limit_clamps_target() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.45"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.target_position_pct == Decimal("0.15")


def test_single_asset_limit_clamps_target() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.20"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase("0.40"), context)
    assert result.action is AdviceAction.INCREASE
    assert result.target_position_pct == Decimal("0.25")


def test_limit_clamp_reduces_when_target_falls_below_current_position() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.30"),
        total_crypto_pct=Decimal("0.30"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase("0.40"), context)
    assert result.action is AdviceAction.REDUCE
    assert result.target_position_pct == Decimal("0.25")


def test_limit_clamp_exits_when_target_is_zero() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.60"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.EXIT
    assert result.target_position_pct == Decimal("0")


def test_limit_clamp_holds_only_when_target_matches_current_position() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.50"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.HOLD
    assert result.target_position_pct == context.current_position_pct


def test_high_correlation_vetoes_new_concentration() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.30"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=Decimal("0.92"),
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.HOLD
    assert result.target_position_pct == Decimal("0.10")


def test_downtrend_exits_a_small_positive_position_targeted_to_zero() -> None:
    result = SignalFusionEngine().generate_advice(
        "BTC/USDT",
        state_result(MarketState.DOWNTREND),
        Decimal("0.01"),
        [],
        [],
        [],
    )
    assert result.action is AdviceAction.EXIT
    assert result.target_position_pct == Decimal("0")


def test_high_volatility_exits_a_small_positive_position_targeted_to_zero() -> None:
    result = SignalFusionEngine().generate_advice(
        "BTC/USDT",
        state_result(MarketState.HIGH_VOLATILITY),
        Decimal("0.01"),
        [],
        [],
        [],
    )
    assert result.action is AdviceAction.EXIT
    assert result.target_position_pct == Decimal("0")


def test_fallback_watches_with_no_position() -> None:
    unknown = cast(MarketStateResult, SimpleNamespace(state=object()))
    result = SignalFusionEngine().generate_advice(
        "BTC/USDT", unknown, Decimal("0"), [], [], []
    )
    assert result.action is AdviceAction.WATCH
    assert result.target_position_pct == Decimal("0")


def test_fallback_holds_an_existing_position() -> None:
    unknown = cast(MarketStateResult, SimpleNamespace(state=object()))
    result = SignalFusionEngine().generate_advice(
        "BTC/USDT", unknown, Decimal("0.10"), [], [], []
    )
    assert result.action is AdviceAction.HOLD
    assert result.target_position_pct == Decimal("0.10")


def test_trend_follow_confidence_threshold_blocks_weak_uptrend_increase() -> None:
    weak = replace(state_result(MarketState.UPTREND), confidence=Decimal("0.69"))
    result = SignalFusionEngine(
        trend_follow_min_confidence=Decimal("0.70")
    ).generate_advice("BTC/USDT", weak, Decimal("0"), [], [], [])

    assert result.action is AdviceAction.WATCH
    assert result.target_position_pct == 0


def test_zero_cooldown_configuration_disables_loss_cooldown() -> None:
    state = state_result(MarketState.UPTREND)
    losses = [Decimal("-1"), Decimal("-1"), Decimal("-1")]

    disabled = SignalFusionEngine(cooldown_after_loss_bars=0).generate_advice(
        "BTC/USDT", state, Decimal("0"), [], [], [], losses
    )
    enabled = SignalFusionEngine(cooldown_after_loss_bars=72).generate_advice(
        "BTC/USDT", state, Decimal("0"), [], [], [], losses
    )

    assert disabled.action is AdviceAction.MINOR_ADD
    assert enabled.action is AdviceAction.WATCH
    assert "72根1h K线" in enabled.invalidation_conditions[0]


def test_consolidation_proximity_uses_configured_edge_threshold() -> None:
    state = replace(
        state_result(MarketState.CONSOLIDATION),
        volatility=VolatilityLevel.LOW,
        volatility_pct=Decimal("0.01"),
    )
    bars = [SimpleNamespace(close=Decimal("109.5"))]

    strict = SignalFusionEngine(
        consolidation_reduce_threshold=Decimal("0.01")
    ).generate_advice("BTC/USDT", state, Decimal("0.10"), bars, [], [])
    broad = SignalFusionEngine(
        consolidation_reduce_threshold=Decimal("0.03")
    ).generate_advice("BTC/USDT", state, Decimal("0.10"), bars, [], [])

    assert strict.action is AdviceAction.HOLD
    assert broad.action is AdviceAction.REDUCE


def test_volatility_reduce_threshold_controls_high_volatility_reduction() -> None:
    state = replace(
        state_result(MarketState.HIGH_VOLATILITY),
        volatility_pct=Decimal("0.045"),
    )
    result = SignalFusionEngine(
        volatility_reduce_threshold=Decimal("0.05")
    ).generate_advice("BTC/USDT", state, Decimal("0.10"), [], [], [])

    assert result.action is AdviceAction.HOLD
    assert result.target_position_pct == Decimal("0.10")


def daily_bars(prices: list[str]) -> list[KlineData]:
    start = datetime(2026, 7, 1, tzinfo=timezone.utc)
    return [
        KlineData(
            timestamp=start + timedelta(days=index),
            symbol="BTC/USDT",
            exchange="TEST",
            interval="1d",
            open=Decimal(price),
            high=Decimal(price),
            low=Decimal(price),
            close=Decimal(price),
            volume=Decimal("1"),
        )
        for index, price in enumerate(prices)
    ]


def daily_bars_at(points: list[tuple[int, str]]) -> list[KlineData]:
    start = datetime(2026, 7, 1, tzinfo=timezone.utc)
    return [
        KlineData(
            timestamp=start + timedelta(days=day),
            symbol="BTC/USDT",
            exchange="TEST",
            interval="1d",
            open=Decimal(price),
            high=Decimal(price),
            low=Decimal(price),
            close=Decimal(price),
            volume=Decimal("1"),
        )
        for day, price in points
    ]


def test_return_correlation_detects_same_and_inverse_returns() -> None:
    left = daily_bars(["100", "110", "104.5", "125.4"])
    same = daily_bars(["200", "220", "209", "250.8"])
    inverse = daily_bars(["100", "90", "94.5", "75.6"])
    same_value = return_correlation(left, same)
    inverse_value = return_correlation(left, inverse)
    assert same_value is not None and same_value > Decimal("0.99")
    assert inverse_value is not None and inverse_value < Decimal("-0.99")


def test_return_correlation_handles_insufficient_and_zero_variance() -> None:
    assert return_correlation(daily_bars(["100", "101"]), daily_bars(["200", "202"])) is None
    assert (
        return_correlation(
            daily_bars(["100", "100", "100"]),
            daily_bars(["200", "202", "204"]),
        )
        is None
    )


def test_return_correlation_aligns_on_common_utc_dates_when_a_day_is_missing() -> None:
    left = daily_bars_at(
        [(0, "100"), (1, "110"), (2, "104.5"), (3, "125.4"), (4, "112.86")]
    )
    right = daily_bars_at(
        [(0, "200"), (1, "220"), (3, "250.8"), (4, "225.72")]
    )
    value = return_correlation(left, right)
    assert value is not None and value > Decimal("0.99")


def test_return_correlation_sorts_common_utc_dates_before_calculation() -> None:
    left = daily_bars_at([(0, "100"), (1, "110"), (2, "104.5"), (3, "125.4")])
    right = list(
        reversed(
            daily_bars_at(
                [(0, "200"), (1, "220"), (2, "209"), (3, "250.8")]
            )
        )
    )
    value = return_correlation(left, right)
    assert value is not None and value > Decimal("0.99")
