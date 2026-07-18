"""Performance, attribution, and fixed verdict gates for advisor validation."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from crypto_quant.advisor_validation.contracts import (
    ANNUALIZATION_DAYS,
    MAX_DRAWDOWN_GATE,
    MIN_ELIGIBLE_WINDOWS,
    POSITIVE_WINDOW_GATE,
    GateResult,
    ValidationVerdict,
)
from crypto_quant.advisor_validation.simulation import NavPoint, SimulatedFill


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    total_return: Decimal
    annualized_return: Decimal | None
    annualized_volatility: Decimal | None
    max_drawdown: Decimal
    recovery_days: int | None
    sharpe: Decimal | None
    calmar: Decimal | None
    turnover: Decimal
    executed_notional: Decimal
    fee_cost: Decimal
    slippage_cost: Decimal


@dataclass(frozen=True, slots=True)
class StateAttribution:
    observation_count: int
    time_ratio: Decimal
    return_contribution: Decimal


@dataclass(frozen=True, slots=True)
class GateInputs:
    base_max_drawdown: Decimal
    stress_total_return: Decimal
    strategy_sharpe: Decimal | None
    benchmark_sharpe: Decimal | None
    positive_window_ratio: Decimal | None
    unsafe_risk_increase_count: int
    eligible_window_count: int
    integrity_failures: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VerdictResult:
    verdict: ValidationVerdict
    gates: tuple[GateResult, ...]
    integrity_failures: tuple[str, ...] = ()


def compute_metrics(
    daily_nav: Sequence[NavPoint],
    fills: Sequence[SimulatedFill],
) -> PerformanceMetrics:
    """Compute 365-day metrics; undefined ratios remain None."""
    ordered = tuple(sorted(daily_nav, key=lambda item: item.timestamp))
    if len(ordered) < 2 or ordered[0].nav <= 0:
        raise ValueError("at least two positive-start daily NAV points are required")
    total_return = ordered[-1].nav / ordered[0].nav - Decimal("1")
    elapsed_days = Decimal(
        str((ordered[-1].timestamp - ordered[0].timestamp).total_seconds() / 86400)
    )
    annualized_return = _annualized_return(
        ordered[0].nav,
        ordered[-1].nav,
        elapsed_days,
    )
    returns = tuple(
        later.nav / earlier.nav - Decimal("1")
        for earlier, later in zip(ordered, ordered[1:])
        if earlier.nav > 0
    )
    mean = sum(returns, Decimal("0")) / Decimal(len(returns))
    variance = sum(
        ((value - mean) ** 2 for value in returns),
        Decimal("0"),
    ) / Decimal(len(returns))
    daily_volatility = variance.sqrt()
    annualizer = Decimal(ANNUALIZATION_DAYS).sqrt()
    annualized_volatility = daily_volatility * annualizer
    sharpe = (
        mean / daily_volatility * annualizer
        if daily_volatility > 0
        else None
    )
    max_drawdown, recovery_days = _drawdown_and_recovery(ordered)
    calmar = (
        annualized_return / max_drawdown
        if annualized_return is not None and max_drawdown > 0
        else None
    )
    executed = sum((fill.executed_notional for fill in fills), Decimal("0"))
    return PerformanceMetrics(
        total_return=total_return,
        annualized_return=annualized_return,
        annualized_volatility=annualized_volatility,
        max_drawdown=max_drawdown,
        recovery_days=recovery_days,
        sharpe=sharpe,
        calmar=calmar,
        turnover=executed / ordered[0].nav,
        executed_notional=executed,
        fee_cost=sum((fill.fee for fill in fills), Decimal("0")),
        slippage_cost=sum((fill.slippage_cost for fill in fills), Decimal("0")),
    )


def compute_state_attribution(
    daily_nav: Sequence[NavPoint],
) -> dict[str, dict[str, StateAttribution]]:
    """Attribute daily portfolio returns to existing per-symbol state labels."""
    ordered = tuple(sorted(daily_nav, key=lambda item: item.timestamp))
    observations: dict[str, dict[str, list[Decimal]]] = {}
    for earlier, later in zip(ordered, ordered[1:]):
        if earlier.nav <= 0:
            continue
        period_return = later.nav / earlier.nav - Decimal("1")
        for symbol, state in earlier.market_states.items():
            observations.setdefault(symbol, {}).setdefault(state, []).append(
                period_return
            )
    result: dict[str, dict[str, StateAttribution]] = {}
    for symbol, states in observations.items():
        total = sum(len(values) for values in states.values())
        result[symbol] = {
            state: StateAttribution(
                observation_count=len(values),
                time_ratio=Decimal(len(values)) / Decimal(total),
                return_contribution=sum(values, Decimal("0")),
            )
            for state, values in sorted(states.items())
        }
    return result


def evaluate_gates(inputs: GateInputs) -> VerdictResult:
    """Apply the six frozen gates with integrity failures taking precedence."""
    if inputs.integrity_failures:
        return VerdictResult(
            ValidationVerdict.INVALID_DATA,
            (),
            tuple(sorted(inputs.integrity_failures)),
        )
    sharpe_passed = (
        inputs.strategy_sharpe is not None
        and inputs.benchmark_sharpe is not None
        and inputs.strategy_sharpe >= inputs.benchmark_sharpe
    )
    positive_passed = (
        inputs.positive_window_ratio is not None
        and inputs.positive_window_ratio >= POSITIVE_WINDOW_GATE
    )
    gates = (
        _gate(
            "base_max_drawdown",
            inputs.base_max_drawdown <= MAX_DRAWDOWN_GATE,
            inputs.base_max_drawdown,
            f"<= {MAX_DRAWDOWN_GATE}",
        ),
        _gate(
            "stress_positive_return",
            inputs.stress_total_return > 0,
            inputs.stress_total_return,
            "> 0",
        ),
        GateResult(
            name="sharpe_vs_risk_matched",
            passed=sharpe_passed,
            actual=(
                str(inputs.strategy_sharpe)
                if inputs.strategy_sharpe is not None
                else None
            ),
            threshold=(
                f">= {inputs.benchmark_sharpe}"
                if inputs.benchmark_sharpe is not None
                else "defined benchmark Sharpe"
            ),
            evidence=("base strategy vs base risk-matched",),
        ),
        GateResult(
            name="positive_half_year_ratio",
            passed=positive_passed,
            actual=(
                str(inputs.positive_window_ratio)
                if inputs.positive_window_ratio is not None
                else None
            ),
            threshold=f">= {POSITIVE_WINDOW_GATE}",
            evidence=(f"eligible_windows={inputs.eligible_window_count}",),
        ),
        _gate(
            "no_unsafe_risk_increase",
            inputs.unsafe_risk_increase_count == 0,
            inputs.unsafe_risk_increase_count,
            "== 0",
        ),
        _gate(
            "minimum_eligible_windows",
            inputs.eligible_window_count >= MIN_ELIGIBLE_WINDOWS,
            inputs.eligible_window_count,
            f">= {MIN_ELIGIBLE_WINDOWS}",
        ),
    )
    verdict = (
        ValidationVerdict.PASS
        if all(gate.passed for gate in gates)
        else ValidationVerdict.FAIL
    )
    return VerdictResult(verdict, gates)


def _annualized_return(
    first: Decimal,
    last: Decimal,
    elapsed_days: Decimal,
) -> Decimal | None:
    if first <= 0 or last <= 0 or elapsed_days <= 0:
        return None
    value = math.pow(
        float(last / first),
        float(Decimal(ANNUALIZATION_DAYS) / elapsed_days),
    ) - 1
    return Decimal(str(value)) if math.isfinite(value) else None


def _drawdown_and_recovery(
    points: Sequence[NavPoint],
) -> tuple[Decimal, int | None]:
    peak_value = points[0].nav
    peak_time = points[0].timestamp
    max_drawdown = Decimal("0")
    drawdown_peak_value = peak_value
    drawdown_peak_time = peak_time
    trough_time = peak_time
    for point in points:
        if point.nav > peak_value:
            peak_value = point.nav
            peak_time = point.timestamp
        drawdown = (
            (peak_value - point.nav) / peak_value
            if peak_value > 0
            else Decimal("0")
        )
        if drawdown > max_drawdown:
            max_drawdown = drawdown
            drawdown_peak_value = peak_value
            drawdown_peak_time = peak_time
            trough_time = point.timestamp
    if max_drawdown == 0:
        return Decimal("0"), 0
    recovery = next(
        (
            point.timestamp
            for point in points
            if point.timestamp > trough_time and point.nav >= drawdown_peak_value
        ),
        None,
    )
    recovery_days = (
        (recovery - drawdown_peak_time).days if recovery is not None else None
    )
    return max_drawdown, recovery_days


def _gate(
    name: str,
    passed: bool,
    actual: Decimal | int,
    threshold: str,
) -> GateResult:
    return GateResult(
        name=name,
        passed=passed,
        actual=str(actual),
        threshold=threshold,
        evidence=(f"{name}={actual}",),
    )
