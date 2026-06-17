"""Position accounting for spot and perpetual futures."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_quant.enums import CollateralType, MarketType, Side
from crypto_quant.execution.models import Fill


@dataclass(slots=True)
class Position:
    """Single-symbol position state."""

    symbol: str
    market_type: MarketType = MarketType.SPOT
    collateral: CollateralType = CollateralType.USDT
    quantity: Decimal = Decimal("0")
    avg_entry_price: Decimal = Decimal("0")
    mark_price: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    funding_accrued: Decimal = Decimal("0")
    leverage: Decimal = Decimal("1")

    def apply_fill(self, fill: Fill) -> None:
        """Apply a fill to quantity, average price, and realized PnL.

        Args:
            fill: Fill report.
        """
        signed_qty = fill.quantity if fill.side == Side.BUY else -fill.quantity
        if self.quantity == 0 or self.quantity * signed_qty > 0:
            self._increase(signed_qty, fill.price)
        else:
            self._reduce_or_flip(signed_qty, fill.price)
        self.mark_price = fill.price

    def update_mark(self, price: Decimal) -> None:
        """Update mark-to-market price.

        Args:
            price: Latest mark price.
        """
        self.mark_price = price

    def apply_funding(self, rate: Decimal) -> Decimal:
        """Apply perpetual futures funding to realized PnL.

        Args:
            rate: Funding rate as decimal fraction.

        Returns:
            Funding payment, positive when paid by the account.
        """
        if self.market_type != MarketType.PERPETUAL or self.quantity == 0:
            return Decimal("0")
        payment = self.quantity * self.mark_price * rate
        self.realized_pnl -= payment
        self.funding_accrued += payment
        return payment

    @property
    def unrealized_pnl(self) -> Decimal:
        """Current unrealized PnL."""
        if self.quantity == 0:
            return Decimal("0")
        return self.quantity * (self.mark_price - self.avg_entry_price)

    @property
    def market_value(self) -> Decimal:
        """Spot market value or derivative notional."""
        return self.quantity * self.mark_price

    def _increase(self, signed_qty: Decimal, price: Decimal) -> None:
        new_abs_qty = abs(self.quantity) + abs(signed_qty)
        weighted = abs(self.quantity) * self.avg_entry_price + abs(signed_qty) * price
        self.quantity += signed_qty
        self.avg_entry_price = weighted / new_abs_qty if new_abs_qty else Decimal("0")

    def _reduce_or_flip(self, signed_qty: Decimal, price: Decimal) -> None:
        closing_qty = min(abs(self.quantity), abs(signed_qty))
        direction = Decimal("1") if self.quantity > 0 else Decimal("-1")
        self.realized_pnl += closing_qty * (price - self.avg_entry_price) * direction
        remaining = self.quantity + signed_qty
        if remaining == 0:
            self.quantity = Decimal("0")
            self.avg_entry_price = Decimal("0")
        elif self.quantity * remaining > 0:
            self.quantity = remaining
        else:
            self.quantity = remaining
            self.avg_entry_price = price

