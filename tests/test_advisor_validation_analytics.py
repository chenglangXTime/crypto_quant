from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from crypto_quant.advisor_validation.analytics import (
    GateInputs,
    compute_metrics,
    compute_state_attribution,
    evaluate_gates,
)
from crypto_quant.advisor_validation.contracts import ValidationVerdict
from crypto_quant.advisor_validation.simulation import NavPoint, SimulatedFill


UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)


def _point(day: int, nav: str, state: str = "震荡整理") -> NavPoint:
    value = Decimal(nav)
    return NavPoint(
        timestamp=START + timedelta(days=day),
        nav=value,
        cash=value,
        allocations={"BTC/USDT": Decimal("0"), "ETH/USDT": Decimal("0")},
        drawdown_pct=Decimal("0"),
        market_states={"BTC/USDT": state},
    )


def _fill() -> SimulatedFill:
    return SimulatedFill(
        advice_run_id="run-1",
        symbol="BTC/USDT",
        side="buy",
        decision_time=START,
        eligible_fill_time=START + timedelta(hours=1),
        target_pct=Decimal("0.10"),
        quantity=Decimal("0.1"),
        reference_price=Decimal("100"),
        fill_price=Decimal("100.05"),
        executed_notional=Decimal("10.005"),
        fee=Decimal("0.010005"),
        slippage_cost=Decimal("0.005"),
        reason_code="fixture",
    )


def test_metrics_compute_return_drawdown_recovery_and_costs() -> None:
    points = (_point(0, "100"), _point(1, "90"), _point(2, "100"), _point(3, "110"))

    metrics = compute_metrics(points, (_fill(),))

    assert metrics.total_return == Decimal("0.10")
    assert metrics.max_drawdown == Decimal("0.10")
    assert metrics.recovery_days == 2
    assert metrics.annualized_return is not None
    assert metrics.annualized_volatility is not None
    assert metrics.annualized_volatility > 0
    assert metrics.sharpe is not None
    assert metrics.calmar is not None
    assert metrics.executed_notional == Decimal("10.005")
    assert metrics.turnover == Decimal("10.005") / Decimal("100")
    assert metrics.fee_cost == Decimal("0.010005")
    assert metrics.slippage_cost == Decimal("0.005")


def test_undefined_ratios_are_none_not_zero_or_infinity() -> None:
    points = (_point(0, "100"), _point(1, "101"), _point(2, "102.01"))

    metrics = compute_metrics(points, ())

    assert metrics.annualized_volatility == 0
    assert metrics.sharpe is None
    assert metrics.max_drawdown == 0
    assert metrics.calmar is None


def test_state_attribution_uses_existing_market_state_values() -> None:
    points = (
        _point(0, "100", "上升趋势"),
        _point(1, "110", "下降趋势"),
        _point(2, "99", "下降趋势"),
    )

    attribution = compute_state_attribution(points)

    assert set(attribution["BTC/USDT"]) == {"上升趋势", "下降趋势"}
    assert attribution["BTC/USDT"]["上升趋势"].observation_count == 1
    assert attribution["BTC/USDT"]["上升趋势"].return_contribution == Decimal("0.10")


@pytest.mark.parametrize(
    (
        "base_dd",
        "stress_return",
        "strategy_sharpe",
        "benchmark_sharpe",
        "positive_ratio",
        "unsafe_increases",
        "eligible",
        "expected",
    ),
    [
        ("0.10", "0.01", "1.2", "1.2", "0.60", 0, 8, ValidationVerdict.PASS),
        ("0.1001", "0.01", "1.2", "1.2", "0.60", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0", "1.2", "1.2", "0.60", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", None, "1.2", "0.60", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", "1.2", "1.2", "0.5999", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", "1.2", "1.2", "0.60", 1, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", "1.2", "1.2", "0.60", 0, 7, ValidationVerdict.FAIL),
    ],
)
def test_mandatory_gate_truth_table(
    base_dd: str,
    stress_return: str,
    strategy_sharpe: str | None,
    benchmark_sharpe: str,
    positive_ratio: str,
    unsafe_increases: int,
    eligible: int,
    expected: ValidationVerdict,
) -> None:
    result = evaluate_gates(
        GateInputs(
            base_max_drawdown=Decimal(base_dd),
            stress_total_return=Decimal(stress_return),
            strategy_sharpe=(
                Decimal(strategy_sharpe) if strategy_sharpe is not None else None
            ),
            benchmark_sharpe=Decimal(benchmark_sharpe),
            positive_window_ratio=Decimal(positive_ratio),
            unsafe_risk_increase_count=unsafe_increases,
            eligible_window_count=eligible,
        )
    )

    assert result.verdict is expected
    assert len(result.gates) == 6


def test_integrity_failure_has_invalid_data_precedence() -> None:
    result = evaluate_gates(
        GateInputs(
            base_max_drawdown=Decimal("0"),
            stress_total_return=Decimal("1"),
            strategy_sharpe=Decimal("2"),
            benchmark_sharpe=Decimal("1"),
            positive_window_ratio=Decimal("1"),
            unsafe_risk_increase_count=0,
            eligible_window_count=10,
            integrity_failures=("DATA_HASH_MISMATCH",),
        )
    )

    assert result.verdict is ValidationVerdict.INVALID_DATA
    assert result.integrity_failures == ("DATA_HASH_MISMATCH",)

