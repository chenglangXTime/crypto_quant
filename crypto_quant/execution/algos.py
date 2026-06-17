"""Execution algorithms for parent order slicing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN

from crypto_quant.enums import Side
from crypto_quant.execution.models import Order, OrderType


@dataclass(frozen=True, slots=True)
class TWAPExecutionAlgorithm:
    """Time-weighted average price slicer."""

    slices: int

    def slice_order(self, parent: Order) -> list[Order]:
        """Split a parent order into equal time slices.

        Args:
            parent: Parent order.

        Returns:
            Child market orders.
        """
        if self.slices <= 0:
            raise ValueError("TWAP slices must be positive.")
        base_qty = (parent.quantity / Decimal(self.slices)).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
        children = []
        remaining = parent.quantity
        for index in range(self.slices):
            qty = base_qty if index < self.slices - 1 else remaining
            children.append(_child_order(parent, qty))
            remaining -= qty
        return children


@dataclass(frozen=True, slots=True)
class VWAPExecutionAlgorithm:
    """Volume-weighted average price slicer using a normalized volume profile."""

    volume_profile: list[Decimal]

    def slice_order(self, parent: Order) -> list[Order]:
        """Split a parent order by expected venue volume.

        Args:
            parent: Parent order.

        Returns:
            Child market orders.
        """
        total_profile = sum(self.volume_profile, Decimal("0"))
        if total_profile <= 0:
            raise ValueError("VWAP volume profile must have positive mass.")
        children = []
        allocated = Decimal("0")
        for index, weight in enumerate(self.volume_profile):
            if index == len(self.volume_profile) - 1:
                qty = parent.quantity - allocated
            else:
                qty = (parent.quantity * weight / total_profile).quantize(Decimal("0.00000001"))
            children.append(_child_order(parent, qty))
            allocated += qty
        return children


def _child_order(parent: Order, quantity: Decimal) -> Order:
    return Order(
        strategy_id=parent.strategy_id,
        symbol=parent.symbol,
        side=Side(parent.side),
        quantity=quantity,
        order_type=OrderType.MARKET,
        price=parent.price,
    )

