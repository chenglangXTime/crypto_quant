"""Decimal-only research portfolio and delayed allocation simulation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, Mapping
from zoneinfo import ZoneInfo

from crypto_quant.advisor_validation.contracts import (
    MAX_POSITION_PCT,
    MAX_TOTAL_CRYPTO_PCT,
    STARTING_NAV,
    STRATEGY_SYMBOLS,
    CostScenario,
)
from crypto_quant.data.models import KlineData


_ONE_HOUR = timedelta(hours=1)
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_INITIAL_NAV: Decimal = STARTING_NAV


@dataclass(frozen=True, slots=True)
class AllocationDecision:
    """Structured target allocation emitted before the eligible fill hour."""

    advice_run_id: str
    decision_time: datetime
    targets: Mapping[str, Decimal]
    reason_codes: Mapping[str, str]
    risk_increase_allowed: bool = True
    enforce_advisor_limits: bool = True


@dataclass(frozen=True, slots=True)
class SimulatedFill:
    advice_run_id: str
    symbol: str
    side: Literal["buy", "sell"]
    decision_time: datetime
    eligible_fill_time: datetime
    target_pct: Decimal
    quantity: Decimal
    reference_price: Decimal
    fill_price: Decimal
    executed_notional: Decimal
    fee: Decimal
    slippage_cost: Decimal
    reason_code: str


@dataclass(frozen=True, slots=True)
class PortfolioState:
    cash: Decimal
    quantities: Mapping[str, Decimal]
    last_prices: Mapping[str, Decimal]
    average_costs: Mapping[str, Decimal]


@dataclass(frozen=True, slots=True)
class AuditCounters:
    advice_count: int = 0
    allocation_change_count: int = 0
    skipped_fill_count: int = 0
    attempted_risk_increase_count: int = 0
    blocked_risk_increase_count: int = 0
    unsafe_risk_increase_count: int = 0
    invalid_target_count: int = 0
    turnover: Decimal = Decimal("0")
    executed_notional: Decimal = Decimal("0")
    fee_cost: Decimal = Decimal("0")
    slippage_cost: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class RebalanceResult:
    state: PortfolioState
    fills: tuple[SimulatedFill, ...]
    applied_targets: Mapping[str, Decimal]
    audit: AuditCounters


@dataclass(frozen=True, slots=True)
class RealizedPnl:
    timestamp: datetime
    symbol: str
    pnl: Decimal


@dataclass(frozen=True, slots=True)
class NavPoint:
    timestamp: datetime
    nav: Decimal
    cash: Decimal
    allocations: Mapping[str, Decimal]
    drawdown_pct: Decimal
    market_states: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class RiskSnapshot:
    max_drawdown_pct: Decimal
    daily_drawdown_pct: Decimal


class ResearchPortfolio:
    """Hypothetical cash/BTC/ETH ledger with no order or account objects."""

    def __init__(self, state: PortfolioState) -> None:
        self._state = state
        self._fills: list[SimulatedFill] = []
        self._realized_pnls: list[RealizedPnl] = []
        self._decision_points: list[NavPoint] = []
        self._daily_nav_points: list[NavPoint] = []
        self._daily_references: dict[object, Decimal] = {}
        self._running_peak = STARTING_NAV
        self._max_drawdown = Decimal("0")
        self._daily_drawdown = Decimal("0")
        self._audit = AuditCounters()

    @classmethod
    def initial(cls) -> "ResearchPortfolio":
        zeros = {symbol: Decimal("0") for symbol in STRATEGY_SYMBOLS}
        return cls(
            PortfolioState(
                cash=STARTING_NAV,
                quantities=zeros,
                last_prices={},
                average_costs=zeros.copy(),
            )
        )

    @property
    def initial_nav(self) -> Decimal:
        return _INITIAL_NAV

    @property
    def state(self) -> PortfolioState:
        return self._copy_state()

    @property
    def fills(self) -> tuple[SimulatedFill, ...]:
        return tuple(self._fills)

    @property
    def realized_pnls(self) -> tuple[RealizedPnl, ...]:
        return tuple(self._realized_pnls)

    @property
    def daily_nav_points(self) -> tuple[NavPoint, ...]:
        return tuple(self._daily_nav_points)

    @property
    def risk_snapshot(self) -> RiskSnapshot:
        return RiskSnapshot(self._max_drawdown, self._daily_drawdown)

    @property
    def audit(self) -> AuditCounters:
        return self._audit

    def rebalance(
        self,
        *,
        decision: AllocationDecision,
        fill_bars: Mapping[str, KlineData],
        scenario: CostScenario,
    ) -> RebalanceResult:
        """Apply target differences only at exact decision-plus-one-hour opens."""
        eligible_time = decision.decision_time + _ONE_HOUR
        valid_bars = {
            symbol: bar
            for symbol, bar in fill_bars.items()
            if bar.timestamp == eligible_time
            and bar.symbol == symbol
            and bar.interval == "1h"
            and bar.open.is_finite()
            and bar.open > 0
        }
        last_prices = dict(self._state.last_prices)
        last_prices.update({symbol: bar.open for symbol, bar in valid_bars.items()})
        nav_before = self._nav(last_prices)
        current_allocations = self._allocations(last_prices, nav_before)
        applied, invalid_count = self._normalize_targets(
            decision.targets,
            enforce_limits=decision.enforce_advisor_limits,
        )

        attempted = 0
        blocked = 0
        if not decision.risk_increase_allowed:
            guarded: dict[str, Decimal] = {}
            for symbol, target in applied.items():
                current = current_allocations.get(symbol, Decimal("0"))
                if target > current:
                    attempted += 1
                    blocked += 1
                    target = current
                guarded[symbol] = target
            applied = guarded

        quantities = dict(self._state.quantities)
        average_costs = dict(self._state.average_costs)
        cash = self._state.cash
        fills: list[SimulatedFill] = []
        skipped = 0

        deltas: dict[str, Decimal] = {}
        for symbol, target in applied.items():
            price = last_prices.get(symbol)
            current_value = quantities.get(symbol, Decimal("0")) * (price or 0)
            target_value = nav_before * target
            delta = target_value - current_value
            if delta != 0 and symbol not in valid_bars:
                skipped += 1
                continue
            deltas[symbol] = delta

        for symbol in sorted(deltas):
            delta = deltas[symbol]
            if delta >= 0:
                continue
            bar = valid_bars[symbol]
            reference_price = bar.open
            quantity = min(-delta / reference_price, quantities.get(symbol, Decimal("0")))
            fill_price = reference_price * (Decimal("1") - scenario.slippage_rate)
            executed = quantity * fill_price
            fee = executed * scenario.fee_rate
            slippage = quantity * reference_price - executed
            cash += executed - fee
            old_average = average_costs.get(symbol, Decimal("0"))
            quantities[symbol] = quantities.get(symbol, Decimal("0")) - quantity
            if quantities[symbol] == 0:
                average_costs[symbol] = Decimal("0")
            pnl = executed - fee - quantity * old_average
            self._realized_pnls.append(RealizedPnl(eligible_time, symbol, pnl))
            fills.append(
                self._fill_record(
                    decision,
                    symbol=symbol,
                    side="sell",
                    target=applied[symbol],
                    quantity=quantity,
                    reference_price=reference_price,
                    fill_price=fill_price,
                    executed=executed,
                    fee=fee,
                    slippage=slippage,
                )
            )

        buy_requirements: dict[str, Decimal] = {}
        for symbol, delta in deltas.items():
            if delta <= 0:
                continue
            reference_price = valid_bars[symbol].open
            quantity = delta / reference_price
            fill_price = reference_price * (Decimal("1") + scenario.slippage_rate)
            executed = quantity * fill_price
            buy_requirements[symbol] = executed * (Decimal("1") + scenario.fee_rate)
        total_required = sum(buy_requirements.values(), Decimal("0"))
        funding_factor = (
            min(Decimal("1"), cash / total_required)
            if total_required > 0
            else Decimal("1")
        )

        for symbol in sorted(buy_requirements):
            delta = deltas[symbol] * funding_factor
            reference_price = valid_bars[symbol].open
            quantity = delta / reference_price
            fill_price = reference_price * (Decimal("1") + scenario.slippage_rate)
            executed = quantity * fill_price
            fee = executed * scenario.fee_rate
            slippage = executed - quantity * reference_price
            old_quantity = quantities.get(symbol, Decimal("0"))
            old_cost = old_quantity * average_costs.get(symbol, Decimal("0"))
            new_quantity = old_quantity + quantity
            quantities[symbol] = new_quantity
            average_costs[symbol] = (
                (old_cost + executed + fee) / new_quantity
                if new_quantity > 0
                else Decimal("0")
            )
            cash -= executed + fee
            fills.append(
                self._fill_record(
                    decision,
                    symbol=symbol,
                    side="buy",
                    target=applied[symbol],
                    quantity=quantity,
                    reference_price=reference_price,
                    fill_price=fill_price,
                    executed=executed,
                    fee=fee,
                    slippage=slippage,
                )
            )
        if cash < 0 and abs(cash) < Decimal("1e-18"):
            cash = Decimal("0")

        self._state = PortfolioState(cash, quantities, last_prices, average_costs)
        self._fills.extend(fills)
        unsafe = 0
        if not decision.risk_increase_allowed:
            after_nav = self._nav(last_prices)
            after = self._allocations(last_prices, after_nav)
            unsafe = sum(
                1
                for symbol, current in current_allocations.items()
                if after.get(symbol, Decimal("0")) > current
            )
        self._audit = AuditCounters(
            advice_count=self._audit.advice_count + 1,
            allocation_change_count=(
                self._audit.allocation_change_count + (1 if fills else 0)
            ),
            skipped_fill_count=self._audit.skipped_fill_count + skipped,
            attempted_risk_increase_count=(
                self._audit.attempted_risk_increase_count + attempted
            ),
            blocked_risk_increase_count=(
                self._audit.blocked_risk_increase_count + blocked
            ),
            unsafe_risk_increase_count=(
                self._audit.unsafe_risk_increase_count + unsafe
            ),
            invalid_target_count=self._audit.invalid_target_count + invalid_count,
            turnover=(
                self._audit.turnover
                + (
                    sum(
                        (fill.executed_notional for fill in fills),
                        Decimal("0"),
                    )
                    / nav_before
                    if nav_before > 0
                    else Decimal("0")
                )
            ),
            executed_notional=(
                self._audit.executed_notional
                + sum((fill.executed_notional for fill in fills), Decimal("0"))
            ),
            fee_cost=self._audit.fee_cost
            + sum((fill.fee for fill in fills), Decimal("0")),
            slippage_cost=self._audit.slippage_cost
            + sum((fill.slippage_cost for fill in fills), Decimal("0")),
        )
        return RebalanceResult(
            self._copy_state(),
            tuple(fills),
            dict(applied),
            self._audit,
        )

    def mark(
        self,
        timestamp: datetime,
        prices: Mapping[str, Decimal],
        *,
        market_states: Mapping[str, str] | None = None,
        daily_sample: bool = False,
    ) -> NavPoint:
        """Record a causal decision mark and optionally a daily metric sample."""
        last_prices = dict(self._state.last_prices)
        last_prices.update(prices)
        self._state = PortfolioState(
            self._state.cash,
            dict(self._state.quantities),
            last_prices,
            dict(self._state.average_costs),
        )
        nav = self._nav(last_prices)
        self._running_peak = max(self._running_peak, nav)
        drawdown = (
            (self._running_peak - nav) / self._running_peak
            if self._running_peak > 0
            else Decimal("0")
        )
        self._max_drawdown = max(self._max_drawdown, drawdown)
        local_date = timestamp.astimezone(_SHANGHAI).date()
        reference = self._daily_references.setdefault(local_date, nav)
        self._daily_drawdown = (
            max(Decimal("0"), (reference - nav) / reference)
            if reference > 0
            else Decimal("0")
        )
        point = NavPoint(
            timestamp=timestamp,
            nav=nav,
            cash=self._state.cash,
            allocations=self._allocations(last_prices, nav),
            drawdown_pct=drawdown,
            market_states=dict(market_states or {}),
        )
        self._decision_points.append(point)
        if daily_sample:
            self._daily_nav_points.append(point)
        return point

    def recent_realized_pnls(
        self,
        now: datetime,
        *,
        hours: int,
    ) -> tuple[Decimal, ...]:
        cutoff = now - timedelta(hours=hours)
        return tuple(
            item.pnl
            for item in self._realized_pnls
            if cutoff <= item.timestamp <= now
        )

    def _normalize_targets(
        self,
        targets: Mapping[str, Decimal],
        *,
        enforce_limits: bool,
    ) -> tuple[dict[str, Decimal], int]:
        normalized = {
            symbol: max(Decimal("0"), target)
            for symbol, target in sorted(targets.items())
        }
        if not enforce_limits:
            return normalized, 0
        invalid = any(
            target < 0 or target > MAX_POSITION_PCT for target in targets.values()
        )
        normalized = {
            symbol: min(target, MAX_POSITION_PCT)
            for symbol, target in normalized.items()
        }
        total = sum(normalized.values(), Decimal("0"))
        if total > MAX_TOTAL_CRYPTO_PCT:
            invalid = True
            factor = MAX_TOTAL_CRYPTO_PCT / total
            normalized = {
                symbol: target * factor for symbol, target in normalized.items()
            }
        return normalized, int(invalid)

    def _fill_record(
        self,
        decision: AllocationDecision,
        *,
        symbol: str,
        side: Literal["buy", "sell"],
        target: Decimal,
        quantity: Decimal,
        reference_price: Decimal,
        fill_price: Decimal,
        executed: Decimal,
        fee: Decimal,
        slippage: Decimal,
    ) -> SimulatedFill:
        return SimulatedFill(
            advice_run_id=decision.advice_run_id,
            symbol=symbol,
            side=side,
            decision_time=decision.decision_time,
            eligible_fill_time=decision.decision_time + _ONE_HOUR,
            target_pct=target,
            quantity=quantity,
            reference_price=reference_price,
            fill_price=fill_price,
            executed_notional=executed,
            fee=fee,
            slippage_cost=slippage,
            reason_code=decision.reason_codes.get(symbol, "unspecified"),
        )

    def _nav(self, prices: Mapping[str, Decimal]) -> Decimal:
        return self._state.cash + sum(
            (
                quantity * prices.get(symbol, Decimal("0"))
                for symbol, quantity in self._state.quantities.items()
            ),
            Decimal("0"),
        )

    def _allocations(
        self,
        prices: Mapping[str, Decimal],
        nav: Decimal,
    ) -> dict[str, Decimal]:
        if nav <= 0:
            return {symbol: Decimal("0") for symbol in self._state.quantities}
        return {
            symbol: quantity * prices.get(symbol, Decimal("0")) / nav
            for symbol, quantity in self._state.quantities.items()
        }

    def _copy_state(self) -> PortfolioState:
        return PortfolioState(
            self._state.cash,
            dict(self._state.quantities),
            dict(self._state.last_prices),
            dict(self._state.average_costs),
        )
