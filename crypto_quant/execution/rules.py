"""Exchange trading rule normalization and validation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Any

from crypto_quant.execution.models import Order, OrderType


@dataclass(frozen=True, slots=True)
class SymbolRules:
    """Spot trading filters for a single symbol."""

    symbol: str
    min_quantity: Decimal = Decimal("0")
    max_quantity: Decimal = Decimal("0")
    quantity_step: Decimal = Decimal("0.00000001")
    min_price: Decimal = Decimal("0")
    max_price: Decimal = Decimal("0")
    price_tick: Decimal = Decimal("0.00000001")
    min_notional: Decimal = Decimal("0")

    @classmethod
    def from_exchange_info(cls, symbol_info: dict[str, Any]) -> "SymbolRules":
        """Build symbol rules from Binance `exchangeInfo` symbol payload.

        Args:
            symbol_info: Single symbol payload from `/api/v3/exchangeInfo`.

        Returns:
            Parsed symbol rules.
        """
        filters = {str(row["filterType"]): row for row in symbol_info.get("filters", [])}
        lot = filters.get("LOT_SIZE", {})
        price = filters.get("PRICE_FILTER", {})
        notional = filters.get("MIN_NOTIONAL", filters.get("NOTIONAL", {}))
        return cls(
            symbol=str(symbol_info["symbol"]),
            min_quantity=Decimal(str(lot.get("minQty", "0"))),
            max_quantity=Decimal(str(lot.get("maxQty", "0"))),
            quantity_step=Decimal(str(lot.get("stepSize", "0.00000001"))),
            min_price=Decimal(str(price.get("minPrice", "0"))),
            max_price=Decimal(str(price.get("maxPrice", "0"))),
            price_tick=Decimal(str(price.get("tickSize", "0.00000001"))),
            min_notional=Decimal(str(notional.get("minNotional", notional.get("notional", "0")))),
        )

    def normalize_order(self, order: Order) -> Order:
        """Normalize order quantity and price in-place.

        Args:
            order: Order to normalize.

        Returns:
            Same order object with exchange-compatible precision.
        """
        order.quantity = floor_to_step(order.quantity, self.quantity_step)
        if order.price is not None:
            order.price = floor_to_step(order.price, self.price_tick)
        if order.stop_price is not None:
            order.stop_price = floor_to_step(order.stop_price, self.price_tick)
        return order

    def validate_order(self, order: Order, reference_price: Decimal | None = None) -> list[str]:
        """Validate an order against exchange filters.

        Args:
            order: Order to validate.
            reference_price: Price used to estimate market-order notional.

        Returns:
            Validation error messages.
        """
        errors = self._quantity_errors(order)
        errors.extend(self._price_errors(order))
        notional_price = order.price or reference_price
        if self.min_notional and notional_price is not None:
            notional = abs(order.quantity * notional_price)
            if notional < self.min_notional:
                errors.append(f"notional {notional} below minNotional {self.min_notional}")
        return errors

    def _quantity_errors(self, order: Order) -> list[str]:
        errors = []
        if order.quantity <= 0:
            errors.append("quantity must be positive")
        if self.min_quantity and order.quantity < self.min_quantity:
            errors.append(f"quantity {order.quantity} below minQty {self.min_quantity}")
        if self.max_quantity and order.quantity > self.max_quantity:
            errors.append(f"quantity {order.quantity} above maxQty {self.max_quantity}")
        return errors

    def _price_errors(self, order: Order) -> list[str]:
        if order.order_type == OrderType.MARKET or order.price is None:
            return []
        errors = []
        if self.min_price and order.price < self.min_price:
            errors.append(f"price {order.price} below minPrice {self.min_price}")
        if self.max_price and order.price > self.max_price:
            errors.append(f"price {order.price} above maxPrice {self.max_price}")
        return errors


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Floor a Decimal value to an exchange step.

    Args:
        value: Input value.
        step: Exchange step size.

    Returns:
        Value rounded down to the nearest step.
    """
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step

