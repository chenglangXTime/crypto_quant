"""Binance Spot REST exchange adapter without a CCXT dependency."""

from __future__ import annotations

import asyncio
import hmac
import os
import time
from decimal import Decimal
from hashlib import sha256
from typing import Any
from urllib.parse import urlencode

from crypto_quant.data.rest import HttpJsonClient, to_binance_symbol
from crypto_quant.enums import Side
from crypto_quant.execution.adapters import BaseExchangeAdapter, RequestBucket
from crypto_quant.execution.models import Fill, Order, OrderState, OrderType
from crypto_quant.execution.rules import SymbolRules


class BinanceSpotRestExchangeAdapter(BaseExchangeAdapter):
    """Signed Binance Spot REST adapter with dry-run and live safety gates."""

    def __init__(
        self,
        *,
        dry_run: bool = True,
        base_url: str = "https://api.binance.com",
        api_key_env: str = "BINANCE_API_KEY",
        secret_env: str = "BINANCE_API_SECRET",
        recv_window_ms: int = 5000,
        http: HttpJsonClient | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.base_url = base_url.rstrip("/")
        self.api_key = os.getenv(api_key_env)
        self.secret = os.getenv(secret_env)
        self.recv_window_ms = recv_window_ms
        self.http = http or HttpJsonClient()
        self.bucket = RequestBucket(capacity=10, refill_per_second=5.0)
        self._rules_cache: dict[str, SymbolRules] = {}

    async def submit_order(self, order: Order) -> list[Fill]:
        """Submit an order to Binance Spot without automatic retry.

        Args:
            order: Order to submit.

        Returns:
            Empty list because exchange fills are queried separately.
        """
        await self.bucket.acquire()
        if self.dry_run:
            return []
        self._assert_live_enabled()
        await self._preflight_live_order(order)
        params = self._order_params(order)
        response = await self._signed_request("POST", "/api/v3/order", params)
        if "orderId" in response:
            order.order_id = str(response["orderId"])
        return []

    async def cancel_order(self, order: Order) -> Order:
        """Cancel an existing Binance order.

        Args:
            order: Order to cancel.

        Returns:
            Local order object.
        """
        await self.bucket.acquire()
        if not self.dry_run:
            self._assert_live_enabled()
            await self._signed_request("DELETE", "/api/v3/order", self._identity_params(order))
        return order

    async def query_order(self, order: Order) -> Order:
        """Query Binance order state with retries for the idempotent read.

        Args:
            order: Order to query.

        Returns:
            Updated order state where mapping is available.
        """
        if self.dry_run:
            return order
        for attempt in range(4):
            try:
                await self.bucket.acquire()
                response = await self._signed_request("GET", "/api/v3/order", self._identity_params(order))
                self._apply_order_status(order, response)
                return order
            except Exception:
                if attempt == 3:
                    raise
                await asyncio.sleep(0.2 * 2**attempt)
        return order

    async def get_symbol_rules(self, symbol: str) -> SymbolRules:
        """Fetch and cache spot trading rules for a symbol.

        Args:
            symbol: Internal symbol such as `BTC/USDT`.

        Returns:
            Parsed symbol rules.
        """
        venue_symbol = to_binance_symbol(symbol)
        if venue_symbol in self._rules_cache:
            return self._rules_cache[venue_symbol]
        payload = await self.http.get_json(f"{self.base_url}/api/v3/exchangeInfo?symbol={venue_symbol}")
        symbols = payload.get("symbols", [])
        if not symbols:
            raise RuntimeError(f"No exchangeInfo payload returned for {symbol}.")
        rules = SymbolRules.from_exchange_info(dict(symbols[0]))
        self._rules_cache[venue_symbol] = rules
        return rules

    async def get_account_balances(self) -> dict[str, Decimal]:
        """Fetch free spot balances from Binance account information.

        Returns:
            Mapping of asset to free balance.
        """
        self._assert_credentials()
        payload = await self._signed_request("GET", "/api/v3/account", {})
        balances: dict[str, Decimal] = {}
        for row in payload.get("balances", []):
            free = Decimal(str(row.get("free", "0")))
            if free > 0:
                balances[str(row["asset"])] = free
        return balances

    async def test_order(self, order: Order) -> dict[str, Any]:
        """Send a signed Binance test order without creating a live order.

        Args:
            order: Order to validate with the exchange.

        Returns:
            Exchange response payload.
        """
        self._assert_credentials()
        await self._preflight_live_order(order)
        return await self._signed_request("POST", "/api/v3/order/test", self._order_params(order))

    async def _signed_request(self, method: str, path: str, params: dict[str, str]) -> Any:
        signed = dict(params)
        signed["recvWindow"] = str(self.recv_window_ms)
        signed["timestamp"] = str(int(time.time() * 1000))
        query = urlencode(signed)
        signature = hmac.new(self._secret_bytes(), query.encode("utf-8"), sha256).hexdigest()
        url = f"{self.base_url}{path}?{query}&signature={signature}"
        return await self.http.request_json(method, url, headers={"X-MBX-APIKEY": self._api_key()})

    async def _preflight_live_order(self, order: Order) -> None:
        rules = await self.get_symbol_rules(order.symbol)
        rules.normalize_order(order)
        errors = rules.validate_order(order, reference_price=order.price)
        errors.extend(await self._balance_errors(order))
        if errors:
            raise RuntimeError("Live order rejected by preflight: " + "; ".join(errors))

    def _order_params(self, order: Order) -> dict[str, str]:
        params = {
            "symbol": to_binance_symbol(order.symbol),
            "side": order.side.value,
            "type": self._order_type(order),
            "quantity": format_decimal(order.quantity),
            "newClientOrderId": order.client_order_id[:36],
        }
        if order.order_type in {OrderType.LIMIT, OrderType.STOP_LIMIT}:
            if order.price is None:
                raise ValueError("Limit orders require a price.")
            params["price"] = format_decimal(order.price)
            params["timeInForce"] = "GTC"
        if order.order_type == OrderType.STOP_LIMIT and order.stop_price is not None:
            params["stopPrice"] = format_decimal(order.stop_price)
        return params

    def _identity_params(self, order: Order) -> dict[str, str]:
        params = {"symbol": to_binance_symbol(order.symbol)}
        if order.order_id:
            params["orderId"] = order.order_id
        else:
            params["origClientOrderId"] = order.client_order_id
        return params

    def _order_type(self, order: Order) -> str:
        if order.order_type == OrderType.MARKET:
            return "MARKET"
        if order.order_type == OrderType.LIMIT:
            return "LIMIT"
        if order.order_type == OrderType.STOP_LIMIT:
            return "STOP_LOSS_LIMIT"
        raise ValueError(f"Unsupported Binance REST order type: {order.order_type}")

    async def _balance_errors(self, order: Order) -> list[str]:
        if order.side != Side.SELL:
            return []
        balances = await self.get_account_balances()
        base_asset = order.symbol.split("/")[0].upper()
        free = balances.get(base_asset, Decimal("0"))
        if order.quantity > free:
            return [f"SELL quantity {order.quantity} exceeds free {base_asset} balance {free}"]
        return []

    def _apply_order_status(self, order: Order, response: dict[str, Any]) -> None:
        status = str(response.get("status", ""))
        if status == "FILLED" and order.state != OrderState.FILLED:
            order.state = OrderState.FILLED
        elif status == "CANCELED" and order.state != OrderState.CANCELLED:
            order.state = OrderState.CANCELLED
        elif status in {"NEW", "PARTIALLY_FILLED"} and order.state == OrderState.CREATED:
            order.state = OrderState.SUBMITTED

    def _assert_live_enabled(self) -> None:
        if os.getenv("CQ_ENABLE_LIVE_TRADING", "").lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Set CQ_ENABLE_LIVE_TRADING=true to allow real exchange order submission.")
        self._assert_credentials()

    def _assert_credentials(self) -> None:
        self._api_key()
        self._secret_bytes()

    def _api_key(self) -> str:
        if not self.api_key:
            raise RuntimeError("BINANCE_API_KEY must be set in the environment.")
        return self.api_key

    def _secret_bytes(self) -> bytes:
        if not self.secret:
            raise RuntimeError("BINANCE_API_SECRET must be set in the environment.")
        return self.secret.encode("utf-8")


def format_decimal(value: Decimal) -> str:
    """Format a Decimal for exchange request parameters.

    Args:
        value: Decimal value.

    Returns:
        Plain decimal string without scientific notation.
    """
    return format(value.normalize(), "f")
