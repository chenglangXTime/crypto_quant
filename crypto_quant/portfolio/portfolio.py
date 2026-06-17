"""Portfolio and account-level accounting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from crypto_quant.enums import CollateralType, MarketType, Side
from crypto_quant.execution.models import Fill
from crypto_quant.portfolio.position import Position


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    """Point-in-time portfolio state."""

    timestamp: datetime
    nav: Decimal
    cash: Decimal
    unrealized_pnl: Decimal
    realized_pnl: Decimal
    margin_usage: Decimal


class Portfolio:
    """Account model tracking cash, positions, PnL, and margin usage."""

    def __init__(self, *, starting_cash: Decimal, quote_currency: str = "USDT") -> None:
        self.cash = starting_cash
        self.quote_currency = quote_currency
        self.positions: dict[str, Position] = {}
        self.realized_fees = Decimal("0")
        self.history: list[PortfolioSnapshot] = []

    def get_position(
        self,
        symbol: str,
        *,
        market_type: MarketType = MarketType.SPOT,
        collateral: CollateralType = CollateralType.USDT,
    ) -> Position:
        """Get or create a position.

        Args:
            symbol: Trading pair.
            market_type: Spot or perpetual.
            collateral: Collateral mode.

        Returns:
            Position object.
        """
        if symbol not in self.positions:
            self.positions[symbol] = Position(symbol, market_type, collateral)
        return self.positions[symbol]

    def apply_fill(
        self,
        fill: Fill,
        *,
        market_type: MarketType = MarketType.SPOT,
        collateral: CollateralType = CollateralType.USDT,
    ) -> None:
        """Apply trade cash movements and position changes.

        Args:
            fill: Fill report.
            market_type: Market type used by the position.
            collateral: Collateral mode.
        """
        notional = fill.quantity * fill.price
        if market_type == MarketType.SPOT:
            if fill.side == Side.BUY:
                self.cash -= notional + fill.fee
            else:
                self.cash += notional - fill.fee
        else:
            self.cash -= fill.fee
        self.realized_fees += fill.fee
        self.get_position(fill.symbol, market_type=market_type, collateral=collateral).apply_fill(fill)

    def mark_to_market(self, symbol: str, price: Decimal, timestamp: datetime) -> PortfolioSnapshot:
        """Update a symbol mark and append a NAV snapshot.

        Args:
            symbol: Trading pair.
            price: Latest mark price.
            timestamp: Snapshot timestamp.

        Returns:
            Portfolio snapshot.
        """
        if symbol in self.positions:
            self.positions[symbol].update_mark(price)
        snapshot = self.snapshot(timestamp)
        self.history.append(snapshot)
        return snapshot

    def snapshot(self, timestamp: datetime) -> PortfolioSnapshot:
        """Create a point-in-time account snapshot.

        Args:
            timestamp: Snapshot timestamp.

        Returns:
            Portfolio snapshot.
        """
        unrealized = sum((pos.unrealized_pnl for pos in self.positions.values()), Decimal("0"))
        realized = sum((pos.realized_pnl for pos in self.positions.values()), Decimal("0")) - self.realized_fees
        margin = self.margin_usage()
        return PortfolioSnapshot(timestamp, self.nav(), self.cash, unrealized, realized, margin)

    def nav(self) -> Decimal:
        """Calculate current net asset value."""
        nav = self.cash
        for position in self.positions.values():
            if position.market_type == MarketType.SPOT:
                nav += position.market_value
            else:
                nav += position.unrealized_pnl
        return nav

    def margin_usage(self) -> Decimal:
        """Calculate aggregate margin usage for perpetual positions."""
        usage = Decimal("0")
        for position in self.positions.values():
            if position.market_type == MarketType.PERPETUAL and position.leverage != 0:
                usage += abs(position.market_value) / position.leverage
        return usage

    def position_abs_notional(self, symbol: str) -> Decimal:
        """Return absolute notional for a symbol.

        Args:
            symbol: Trading pair.

        Returns:
            Absolute notional based on current mark.
        """
        position = self.positions.get(symbol)
        if position is None:
            return Decimal("0")
        return abs(position.market_value)

