"""Pre-trade risk checks and global kill switch."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from crypto_quant.enums import Side
from crypto_quant.events import Event, EventEngine, EventType
from crypto_quant.execution.models import Order
from crypto_quant.portfolio.portfolio import Portfolio


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """Global risk limit parameters."""

    max_position_abs: Decimal
    max_position_nav_pct: Decimal
    max_daily_drawdown_pct: Decimal
    max_total_drawdown_pct: Decimal
    max_correlation: Decimal
    order_limit_per_minute: int


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """Pre-trade risk decision."""

    approved: bool
    reason: str = ""


class RiskManager:
    """Pre-trade risk engine with drawdown breaker and throttling."""

    def __init__(self, limits: RiskLimits, event_engine: EventEngine | None = None) -> None:
        self.limits = limits
        self.event_engine = event_engine
        self.kill_switch_active = False
        self._order_times: dict[str, deque[datetime]] = defaultdict(deque)
        self._equity_high: Decimal | None = None
        self._daily_start_equity: Decimal | None = None
        self._daily_date: object | None = None

    def update_equity(self, equity: Decimal, timestamp: datetime) -> RiskDecision:
        """Update equity state and evaluate drawdown circuit breakers.

        Args:
            equity: Current account NAV.
            timestamp: Current timestamp.

        Returns:
            Risk decision indicating whether trading remains allowed.
        """
        if self._equity_high is None or equity > self._equity_high:
            self._equity_high = equity
        if self._daily_date != timestamp.date():
            self._daily_date = timestamp.date()
            self._daily_start_equity = equity
        total_dd = self._drawdown(equity, self._equity_high)
        daily_dd = self._drawdown(equity, self._daily_start_equity)
        if total_dd > self.limits.max_total_drawdown_pct:
            self.kill_switch_active = True
            return RiskDecision(False, f"total drawdown {total_dd:.4f} exceeds limit")
        if daily_dd > self.limits.max_daily_drawdown_pct:
            self.kill_switch_active = True
            return RiskDecision(False, f"daily drawdown {daily_dd:.4f} exceeds limit")
        return RiskDecision(True)

    def check_order(
        self,
        order: Order,
        portfolio: Portfolio,
        *,
        timestamp: datetime | None = None,
        correlations: dict[tuple[str, str], Decimal] | None = None,
    ) -> RiskDecision:
        """Run pre-trade checks for an order.

        Args:
            order: Candidate order.
            portfolio: Current account state.
            timestamp: Current timestamp, defaults to now.
            correlations: Optional pairwise strategy/symbol correlations.

        Returns:
            Approval decision and rejection reason.
        """
        now = timestamp or datetime.now(timezone.utc)
        if self.kill_switch_active:
            return RiskDecision(False, "kill switch active")
        throttle = self._check_throttle(order.symbol, now)
        if not throttle.approved:
            return throttle
        position = portfolio.positions.get(order.symbol)
        mark = order.price or (position.mark_price if position else Decimal("0"))
        post_notional = self._post_trade_notional(order, portfolio, mark)
        nav = max(portfolio.nav(), Decimal("1"))
        if post_notional > self.limits.max_position_abs:
            return RiskDecision(False, "absolute position limit exceeded")
        if post_notional / nav > self.limits.max_position_nav_pct:
            return RiskDecision(False, "NAV position percentage limit exceeded")
        if correlations and any(abs(value) > self.limits.max_correlation for value in correlations.values()):
            return RiskDecision(False, "correlation exposure limit exceeded")
        return RiskDecision(True)

    def register_order(self, order: Order, timestamp: datetime) -> None:
        """Record an accepted order for frequency throttling.

        Args:
            order: Accepted order.
            timestamp: Order timestamp.
        """
        self._order_times[order.symbol].append(timestamp)

    async def trigger_kill_switch(self, reason: str) -> None:
        """Activate global kill switch and publish a circuit breaker event.

        Args:
            reason: Human-readable trigger reason.
        """
        self.kill_switch_active = True
        if self.event_engine is not None:
            await self.event_engine.publish(Event(EventType.KILL_SWITCH, reason))

    def _check_throttle(self, symbol: str, now: datetime) -> RiskDecision:
        bucket = self._order_times[symbol]
        while bucket and now - bucket[0] > timedelta(minutes=1):
            bucket.popleft()
        if len(bucket) >= self.limits.order_limit_per_minute:
            return RiskDecision(False, "order frequency limit exceeded")
        return RiskDecision(True)

    def _post_trade_notional(self, order: Order, portfolio: Portfolio, mark: Decimal) -> Decimal:
        position = portfolio.positions.get(order.symbol)
        current_qty = position.quantity if position is not None else Decimal("0")
        signed_qty = order.quantity if order.side == Side.BUY else -order.quantity
        return abs((current_qty + signed_qty) * mark)

    def _drawdown(self, equity: Decimal, reference: Decimal | None) -> Decimal:
        if reference is None or reference <= 0:
            return Decimal("0")
        return max(Decimal("0"), (reference - equity) / reference)

