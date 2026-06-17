"""Exchange adapter contracts and implementations."""

from __future__ import annotations

import asyncio
import os
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from crypto_quant.data.models import KlineData
from crypto_quant.enums import Side
from crypto_quant.execution.models import Fill, Order, OrderType
from crypto_quant.execution.slippage import FeeSchedule, SlippageModel


class BaseExchangeAdapter(ABC):
    """Base exchange adapter contract."""

    @abstractmethod
    async def submit_order(self, order: Order) -> list[Fill]:
        """Submit an order without automatic retry.

        Args:
            order: Order to submit.

        Returns:
            Fills reported immediately by the venue or simulator.
        """

    @abstractmethod
    async def cancel_order(self, order: Order) -> Order:
        """Cancel an open order.

        Args:
            order: Order to cancel.

        Returns:
            Updated order.
        """

    @abstractmethod
    async def query_order(self, order: Order) -> Order:
        """Query latest order status.

        Args:
            order: Order to query.

        Returns:
            Updated order.
        """


class RequestBucket:
    """Token bucket used for exchange request throttling."""

    def __init__(self, *, capacity: int, refill_per_second: float) -> None:
        self.capacity = capacity
        self.refill_per_second = refill_per_second
        self._tokens = float(capacity)
        self._updated_at = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until one request token is available."""
        async with self._lock:
            while self._tokens < 1:
                self._refill(time.monotonic())
                if self._tokens < 1:
                    await asyncio.sleep(0.05)
            self._tokens -= 1

    def _refill(self, now: float) -> None:
        elapsed = now - self._updated_at
        self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_second)
        self._updated_at = now


class SimulatedExchangeAdapter(BaseExchangeAdapter):
    """Backtest exchange simulator with slippage and fees."""

    def __init__(self, slippage: SlippageModel, fees: FeeSchedule) -> None:
        self.slippage = slippage
        self.fees = fees
        self._market_bar: KlineData | None = None

    def set_market_bar(self, bar: KlineData) -> None:
        """Set the bar used for the next simulated fill.

        Args:
            bar: Current market bar.
        """
        self._market_bar = bar

    async def submit_order(self, order: Order) -> list[Fill]:
        """Fill a simulated order when bar conditions allow it.

        Args:
            order: Order to simulate.

        Returns:
            Zero or one fill for the current bar.
        """
        if self._market_bar is None:
            raise RuntimeError("Simulated exchange requires a market bar before submit.")
        if order.order_type == OrderType.LIMIT and order.price is not None:
            if not self._limit_touched(order, self._market_bar):
                return []
            price = order.price
            liquidity = "maker"
        else:
            price = self.slippage.estimate_price(self._market_bar.close, order.side)
            liquidity = "taker"
        fee = self.fees.calculate(order.quantity * price, liquidity=liquidity)
        return [
            Fill(
                order_id=order.order_id,
                symbol=order.symbol,
                side=order.side,
                quantity=order.quantity,
                price=price,
                fee=fee,
                liquidity=liquidity,
                timestamp=self._market_bar.timestamp,
            )
        ]

    async def cancel_order(self, order: Order) -> Order:
        """Cancel a simulated order.

        Args:
            order: Order to cancel.

        Returns:
            Same order object for caller-side state transition.
        """
        return order

    async def query_order(self, order: Order) -> Order:
        """Return current simulated order state.

        Args:
            order: Order to query.

        Returns:
            Same order object.
        """
        return order

    def _limit_touched(self, order: Order, bar: KlineData) -> bool:
        if order.price is None:
            return False
        if order.side == Side.BUY:
            return bar.low <= order.price
        return bar.high >= order.price


class BinanceExchangeAdapter(BaseExchangeAdapter):
    """Binance adapter with dry-run mode and safe API-key loading."""

    def __init__(
        self,
        *,
        dry_run: bool = True,
        api_key_env: str = "BINANCE_API_KEY",
        secret_env: str = "BINANCE_API_SECRET",
    ) -> None:
        self.dry_run = dry_run
        self.api_key = os.getenv(api_key_env)
        self.secret = os.getenv(secret_env)
        self.bucket = RequestBucket(capacity=10, refill_per_second=5.0)
        self._exchange: Any | None = None

    async def submit_order(self, order: Order) -> list[Fill]:
        """Submit an order to Binance or log dry-run intent.

        Args:
            order: Order to submit.

        Returns:
            Immediate fills if available; live submits usually return no fills.
        """
        await self.bucket.acquire()
        if self.dry_run:
            return []
        exchange = self._load_exchange()
        await asyncio.to_thread(
            exchange.create_order,
            order.symbol,
            order.order_type.value.lower(),
            order.side.value.lower(),
            float(order.quantity),
            float(order.price) if order.price is not None else None,
        )
        return []

    async def cancel_order(self, order: Order) -> Order:
        """Cancel an order on Binance.

        Args:
            order: Order to cancel.

        Returns:
            Updated local order.
        """
        await self.bucket.acquire()
        if not self.dry_run:
            exchange = self._load_exchange()
            await asyncio.to_thread(exchange.cancel_order, order.order_id, order.symbol)
        return order

    async def query_order(self, order: Order) -> Order:
        """Query order status with retry for idempotent reads.

        Args:
            order: Order to query.

        Returns:
            Local order object after successful query or dry-run.
        """
        if self.dry_run:
            return order
        for attempt in range(4):
            try:
                await self.bucket.acquire()
                exchange = self._load_exchange()
                await asyncio.to_thread(exchange.fetch_order, order.order_id, order.symbol)
                return order
            except Exception:
                if attempt == 3:
                    raise
                await asyncio.sleep(0.2 * 2**attempt)
        return order

    def _load_exchange(self) -> Any:
        if self._exchange is not None:
            return self._exchange
        if not self.api_key or not self.secret:
            raise RuntimeError("Binance API keys must be provided through environment variables.")
        import ccxt

        self._exchange = ccxt.binance({"apiKey": self.api_key, "secret": self.secret})
        return self._exchange
