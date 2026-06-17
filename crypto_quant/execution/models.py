"""Order and fill models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from uuid import uuid4

from crypto_quant.enums import Side


class OrderState(str, Enum):
    """Order lifecycle states."""

    CREATED = "CREATED"
    SUBMITTED = "SUBMITTED"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"


class OrderType(str, Enum):
    """Supported order types."""

    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP_LIMIT = "STOP_LIMIT"
    TRAILING_STOP = "TRAILING_STOP"


_VALID_TRANSITIONS = {
    OrderState.CREATED: {OrderState.SUBMITTED, OrderState.CANCELLED},
    OrderState.SUBMITTED: {OrderState.PARTIAL, OrderState.FILLED, OrderState.CANCELLED},
    OrderState.PARTIAL: {OrderState.PARTIAL, OrderState.FILLED, OrderState.CANCELLED},
    OrderState.FILLED: set(),
    OrderState.CANCELLED: set(),
}


@dataclass(slots=True)
class Fill:
    """Execution fill report."""

    order_id: str
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    fee: Decimal
    liquidity: str
    timestamp: datetime


@dataclass(slots=True)
class Order:
    """Order instruction and mutable state."""

    strategy_id: str
    symbol: str
    side: Side
    quantity: Decimal
    order_type: OrderType
    price: Decimal | None = None
    stop_price: Decimal | None = None
    client_order_id: str = field(default_factory=lambda: uuid4().hex)
    order_id: str = field(default_factory=lambda: uuid4().hex)
    state: OrderState = OrderState.CREATED
    filled_quantity: Decimal = Decimal("0")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def transition(self, new_state: OrderState) -> None:
        """Move the order to a valid lifecycle state.

        Args:
            new_state: Target order state.
        """
        if new_state not in _VALID_TRANSITIONS[self.state]:
            raise ValueError(f"Invalid order transition: {self.state} -> {new_state}")
        self.state = new_state
        self.updated_at = datetime.now(timezone.utc)

    def record_fill(self, fill: Fill) -> None:
        """Apply a fill update to the order.

        Args:
            fill: Fill report for this order.
        """
        if fill.order_id != self.order_id:
            raise ValueError("Fill order_id does not match order.")
        self.filled_quantity += fill.quantity
        if self.filled_quantity < self.quantity:
            self.transition(OrderState.PARTIAL)
        else:
            self.filled_quantity = self.quantity
            self.transition(OrderState.FILLED)

