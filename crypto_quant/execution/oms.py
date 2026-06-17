"""Order management system."""

from __future__ import annotations

from decimal import Decimal

from crypto_quant.enums import Side
from crypto_quant.events import Event, EventEngine, EventType
from crypto_quant.execution.adapters import BaseExchangeAdapter
from crypto_quant.execution.models import Fill, Order, OrderState, OrderType


class OrderManagementSystem:
    """Centralized order state manager."""

    def __init__(self, adapter: BaseExchangeAdapter, event_engine: EventEngine | None = None) -> None:
        self.adapter = adapter
        self.event_engine = event_engine
        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []

    def create_order(
        self,
        *,
        strategy_id: str,
        symbol: str,
        side: Side,
        quantity: Decimal,
        order_type: OrderType = OrderType.MARKET,
        price: Decimal | None = None,
    ) -> Order:
        """Create a new order in CREATED state.

        Args:
            strategy_id: Strategy that owns the order.
            symbol: Trading pair.
            side: Buy or sell.
            quantity: Base quantity.
            order_type: Order type.
            price: Optional limit or reference price.

        Returns:
            New order object.
        """
        order = Order(strategy_id, symbol, side, quantity, order_type, price=price)
        self.orders[order.order_id] = order
        return order

    async def submit(self, order: Order) -> list[Fill]:
        """Submit an order and publish order/fill events.

        Args:
            order: Order to submit.

        Returns:
            Fills produced by the adapter.
        """
        order.transition(OrderState.SUBMITTED)
        await self._publish(EventType.ORDER, order)
        fills = await self.adapter.submit_order(order)
        for fill in fills:
            order.record_fill(fill)
            self.fills.append(fill)
            await self._publish(EventType.FILL, fill)
            await self._publish(EventType.ORDER, order)
        return fills

    async def cancel(self, order: Order) -> Order:
        """Cancel an open order.

        Args:
            order: Order to cancel.

        Returns:
            Cancelled order.
        """
        await self.adapter.cancel_order(order)
        order.transition(OrderState.CANCELLED)
        await self._publish(EventType.ORDER, order)
        return order

    async def cancel_all(self) -> list[Order]:
        """Cancel all active orders.

        Returns:
            Orders cancelled by this call.
        """
        cancelled: list[Order] = []
        for order in list(self.orders.values()):
            if order.state in {OrderState.CREATED, OrderState.SUBMITTED, OrderState.PARTIAL}:
                cancelled.append(await self.cancel(order))
        return cancelled

    async def _publish(self, event_type: EventType, payload: object) -> None:
        if self.event_engine is not None:
            await self.event_engine.publish(Event(event_type, payload))

