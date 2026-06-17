"""Operator workbench for market checks, signals, paper trading, and live orders."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from typing import Any

from crypto_quant.config import TradingSystemConfig
from crypto_quant.data.models import KlineData
from crypto_quant.data.rest import BinanceSpotMarketData, CoinGeckoMarketData, CompositeMarketDataService, MarketSnapshot
from crypto_quant.enums import Side
from crypto_quant.events import EventEngine
from crypto_quant.execution.binance_rest import BinanceSpotRestExchangeAdapter
from crypto_quant.execution.models import Fill, Order, OrderType
from crypto_quant.execution.oms import OrderManagementSystem
from crypto_quant.execution.rules import SymbolRules
from crypto_quant.execution.slippage import FeeSchedule, SlippageModel
from crypto_quant.portfolio.portfolio import Portfolio
from crypto_quant.risk.manager import RiskLimits, RiskManager
from crypto_quant.trading.paper import PaperStateStore


@dataclass(frozen=True, slots=True)
class SignalPreview:
    """Human-readable trading signal preview."""

    symbol: str
    side: Side | None
    reason: str
    close: Decimal
    channel_high: Decimal
    channel_low: Decimal
    quantity: Decimal
    target_quote: Decimal
    risk_approved: bool
    risk_reason: str


@dataclass(frozen=True, slots=True)
class OrderPreflight:
    """Pre-trade order validation report."""

    symbol: str
    side: Side
    requested_quantity: Decimal
    normalized_quantity: Decimal
    reference_price: Decimal
    notional: Decimal
    risk_approved: bool
    risk_reason: str
    exchange_approved: bool
    exchange_errors: list[str]
    min_notional: Decimal
    quantity_step: Decimal
    price_tick: Decimal


class TradingWorkbench:
    """High-level facade for practical trading operations."""

    def __init__(
        self,
        config: TradingSystemConfig,
        *,
        market_data: CompositeMarketDataService | None = None,
        state_store: PaperStateStore | None = None,
    ) -> None:
        self.config = config
        self.market_data = market_data or self._default_market_data()
        self.state_store = state_store or PaperStateStore()

    async def market_snapshot(self, symbol: str) -> MarketSnapshot:
        """Fetch the latest external market snapshot.

        Args:
            symbol: Trading pair.

        Returns:
            Market snapshot.
        """
        return await self.market_data.snapshot(symbol)

    async def signal_preview(
        self,
        *,
        symbol: str,
        interval: str,
        window: int,
        target_quote: Decimal,
    ) -> SignalPreview:
        """Evaluate Donchian breakout signal against live candles.

        Args:
            symbol: Trading pair.
            interval: Candle interval.
            window: Donchian channel lookback.
            target_quote: Target quote notional for the candidate order.

        Returns:
            Signal preview with risk result.
        """
        bars = await self.market_data.klines(symbol, interval, window + 1)
        if len(bars) <= window:
            raise RuntimeError(f"Need at least {window + 1} bars, received {len(bars)}.")
        side, reason, high, low = self._donchian_signal(bars, window)
        side, reason, quantity = self._signal_quantity(symbol, side, reason, target_quote, bars[-1].close)
        risk = self._risk_decision(symbol, side, quantity, bars[-1].close)
        return SignalPreview(symbol, side, reason, bars[-1].close, high, low, quantity, target_quote, *risk)

    async def paper_order(
        self,
        *,
        symbol: str,
        side: Side,
        quantity: Decimal | None = None,
        target_quote: Decimal | None = None,
    ) -> dict[str, Any]:
        """Execute a paper trade at the latest live market price.

        Args:
            symbol: Trading pair.
            side: Buy or sell.
            quantity: Optional base quantity.
            target_quote: Optional quote notional.

        Returns:
            JSON-serializable execution summary.
        """
        snapshot = await self.market_snapshot(symbol)
        portfolio = self._load_portfolio()
        order = self._build_order("manual_paper", symbol, side, quantity, target_quote, snapshot.last_price)
        sell_check = self._spot_sell_check(portfolio, order)
        if sell_check:
            return self._rejected_payload(snapshot, order, sell_check, portfolio)
        risk = self._risk_manager().check_order(order, portfolio, timestamp=snapshot.timestamp)
        if not risk.approved:
            return self._rejected_payload(snapshot, order, risk.reason, portfolio)
        fill = self._paper_fill(order, snapshot)
        portfolio.apply_fill(fill)
        portfolio.mark_to_market(symbol, snapshot.last_price, snapshot.timestamp)
        self.state_store.save(portfolio)
        return self._filled_payload(snapshot, order, fill, portfolio)

    async def submit_live_order(
        self,
        *,
        symbol: str,
        side: Side,
        quantity: Decimal | None = None,
        target_quote: Decimal | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Submit a live order after explicit operator confirmation.

        Args:
            symbol: Trading pair.
            side: Buy or sell.
            quantity: Optional base quantity.
            target_quote: Optional quote notional.
            confirmed: Operator confirmation flag.

        Returns:
            JSON-serializable order summary.
        """
        if not confirmed:
            raise RuntimeError("Live order requires --confirm-live.")
        snapshot = await self.market_snapshot(symbol)
        order = self._build_order("manual_live", symbol, side, quantity, target_quote, snapshot.last_price)
        risk = self._risk_manager().check_order(order, self._load_portfolio(), timestamp=snapshot.timestamp)
        if not risk.approved:
            return self._rejected_payload(snapshot, order, risk.reason, self._load_portfolio())
        adapter = BinanceSpotRestExchangeAdapter(dry_run=False, base_url=self._base_url())
        oms = OrderManagementSystem(adapter, EventEngine())
        oms.orders[order.order_id] = order
        await oms.submit(order)
        return {"status": "submitted", "order_id": order.order_id, "symbol": symbol, "side": side.value}

    async def submit_test_order(
        self,
        *,
        symbol: str,
        side: Side,
        quantity: Decimal | None = None,
        target_quote: Decimal | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Submit a signed exchange test order without live execution.

        Args:
            symbol: Trading pair.
            side: Buy or sell.
            quantity: Optional base quantity.
            target_quote: Optional quote notional.
            confirmed: Operator confirmation flag.

        Returns:
            JSON-compatible test result.
        """
        if not confirmed:
            raise RuntimeError("Test order requires --confirm-test.")
        snapshot = await self.market_snapshot(symbol)
        order = self._build_order("manual_test", symbol, side, quantity, target_quote, snapshot.last_price)
        adapter = BinanceSpotRestExchangeAdapter(dry_run=True, base_url=self._base_url())
        response = await adapter.test_order(order)
        return {
            "status": "accepted_by_test_endpoint",
            "exchange_response": response,
            "symbol": symbol,
            "side": side.value,
            "quantity": str(order.quantity),
        }

    async def preflight_order(
        self,
        *,
        symbol: str,
        side: Side,
        quantity: Decimal | None = None,
        target_quote: Decimal | None = None,
    ) -> OrderPreflight:
        """Validate an order without sending it to the exchange.

        Args:
            symbol: Trading pair.
            side: Buy or sell.
            quantity: Optional base quantity.
            target_quote: Optional quote notional.

        Returns:
            Preflight report.
        """
        snapshot = await self.market_snapshot(symbol)
        order = self._build_order("preflight", symbol, side, quantity, target_quote, snapshot.last_price)
        requested = order.quantity
        rules, source_errors = await self._symbol_rules_with_fallback(symbol)
        if rules is None:
            return self._failed_preflight(order, requested, snapshot.last_price, source_errors)
        rules.normalize_order(order)
        exchange_errors = rules.validate_order(order, reference_price=snapshot.last_price)
        risk = self._risk_manager().check_order(order, self._load_portfolio(), timestamp=snapshot.timestamp)
        return OrderPreflight(
            symbol=symbol,
            side=side,
            requested_quantity=requested,
            normalized_quantity=order.quantity,
            reference_price=snapshot.last_price,
            notional=order.quantity * snapshot.last_price,
            risk_approved=risk.approved,
            risk_reason=risk.reason,
            exchange_approved=not exchange_errors,
            exchange_errors=exchange_errors,
            min_notional=rules.min_notional,
            quantity_step=rules.quantity_step,
            price_tick=rules.price_tick,
        )

    async def live_account_balances(self) -> dict[str, str]:
        """Fetch free exchange balances using signed account access.

        Returns:
            JSON-compatible free-balance mapping.
        """
        adapter = BinanceSpotRestExchangeAdapter(dry_run=True, base_url=self._base_url())
        balances = await adapter.get_account_balances()
        return {asset: str(amount) for asset, amount in sorted(balances.items())}

    async def paper_portfolio(self, symbol: str | None = None) -> dict[str, Any]:
        """Read the local paper portfolio.

        Args:
            symbol: Optional symbol to mark before reporting.

        Returns:
            JSON-compatible paper account state.
        """
        portfolio = self._load_portfolio()
        if symbol is not None:
            snapshot = await self.market_snapshot(symbol)
            portfolio.mark_to_market(symbol, snapshot.last_price, snapshot.timestamp)
        return self._portfolio_payload(portfolio)

    async def run_once(
        self,
        *,
        symbol: str,
        interval: str,
        window: int,
        target_quote: Decimal,
        mode: str,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Evaluate the strategy once and optionally execute the signal.

        Args:
            symbol: Trading pair.
            interval: Candle interval.
            window: Donchian channel window.
            target_quote: Target quote notional.
            mode: `preview`, `paper`, or `live`.
            confirmed: Live trading confirmation flag.

        Returns:
            Signal or execution payload.
        """
        preview = await self.signal_preview(symbol=symbol, interval=interval, window=window, target_quote=target_quote)
        if preview.side is None or mode == "preview":
            return {"status": "preview", "signal": self.preview_to_dict(preview)}
        if mode == "paper":
            return await self.paper_order(symbol=symbol, side=preview.side, quantity=preview.quantity)
        if mode == "live":
            return await self.submit_live_order(
                symbol=symbol,
                side=preview.side,
                quantity=preview.quantity,
                confirmed=confirmed,
            )
        raise ValueError(f"Unsupported run mode: {mode}")

    def preview_to_dict(self, preview: SignalPreview) -> dict[str, Any]:
        """Convert a signal preview to JSON-compatible data.

        Args:
            preview: Signal preview.

        Returns:
            Dictionary payload.
        """
        return {
            "symbol": preview.symbol,
            "side": preview.side.value if preview.side else "HOLD",
            "reason": preview.reason,
            "close": str(preview.close),
            "channel_high": str(preview.channel_high),
            "channel_low": str(preview.channel_low),
            "quantity": str(preview.quantity),
            "target_quote": str(preview.target_quote),
            "risk_approved": preview.risk_approved,
            "risk_reason": preview.risk_reason,
        }

    def preflight_to_dict(self, report: OrderPreflight) -> dict[str, Any]:
        """Convert a preflight report to JSON-compatible data.

        Args:
            report: Order preflight report.

        Returns:
            Dictionary payload.
        """
        return {
            "symbol": report.symbol,
            "side": report.side.value,
            "requested_quantity": str(report.requested_quantity),
            "normalized_quantity": str(report.normalized_quantity),
            "reference_price": str(report.reference_price),
            "notional": str(report.notional),
            "risk_approved": report.risk_approved,
            "risk_reason": report.risk_reason,
            "exchange_approved": report.exchange_approved,
            "exchange_errors": report.exchange_errors,
            "min_notional": str(report.min_notional),
            "quantity_step": str(report.quantity_step),
            "price_tick": str(report.price_tick),
        }

    def _default_market_data(self) -> CompositeMarketDataService:
        base_url = self._base_url()
        primary = BinanceSpotMarketData(base_url=base_url, exchange=self.config.data.exchange)
        fallbacks = []
        if base_url.rstrip("/") != "https://api.binance.us":
            fallbacks.append(BinanceSpotMarketData(base_url="https://api.binance.us", exchange="BINANCE_US"))
        coingecko = CoinGeckoMarketData(api_key=os.getenv("COINGECKO_API_KEY"))
        return CompositeMarketDataService(primary, fallbacks=fallbacks, coingecko=coingecko)

    def _base_url(self) -> str:
        return str(getattr(self.config.data, "base_url", "https://api.binance.com"))

    async def _symbol_rules_with_fallback(self, symbol: str) -> tuple[SymbolRules | None, list[str]]:
        errors: list[str] = []
        urls = [self._base_url()]
        if self._base_url().rstrip("/") != "https://api.binance.us":
            urls.append("https://api.binance.us")
        for url in urls:
            try:
                rules = await BinanceSpotRestExchangeAdapter(dry_run=True, base_url=url).get_symbol_rules(symbol)
                return rules, errors
            except Exception as exc:
                errors.append(f"{url}: {exc}")
        return None, errors

    def _donchian_signal(self, bars: list[KlineData], window: int) -> tuple[Side | None, str, Decimal, Decimal]:
        history = bars[-(window + 1) : -1]
        channel_high = max(bar.high for bar in history)
        channel_low = min(bar.low for bar in history)
        close = bars[-1].close
        if close > channel_high:
            return Side.BUY, "donchian_breakout", channel_high, channel_low
        if close < channel_low:
            return Side.SELL, "donchian_channel_exit", channel_high, channel_low
        return None, "inside_channel", channel_high, channel_low

    def _signal_quantity(
        self,
        symbol: str,
        side: Side | None,
        reason: str,
        target_quote: Decimal,
        price: Decimal,
    ) -> tuple[Side | None, str, Decimal]:
        if side is None:
            return None, reason, Decimal("0")
        if side == Side.BUY:
            return side, reason, self._quantity(target_quote, price)
        position = self._load_portfolio().positions.get(symbol)
        held = max(position.quantity, Decimal("0")) if position is not None else Decimal("0")
        if held <= 0:
            return None, "exit_signal_no_position", Decimal("0")
        return side, reason, held

    def _risk_decision(
        self,
        symbol: str,
        side: Side | None,
        quantity: Decimal,
        price: Decimal,
    ) -> tuple[bool, str]:
        if side is None:
            return True, ""
        order = Order("signal_preview", symbol, side, quantity, OrderType.MARKET, price=price)
        portfolio = self._load_portfolio()
        decision = self._risk_manager().check_order(order, portfolio)
        return decision.approved, decision.reason

    def _load_portfolio(self) -> Portfolio:
        return self.state_store.load(
            starting_cash=self.config.portfolio.starting_cash,
            quote_currency=self.config.portfolio.quote_currency,
        )

    def _risk_manager(self) -> RiskManager:
        limits = RiskLimits(
            max_position_abs=self.config.risk.max_position_abs,
            max_position_nav_pct=self.config.risk.max_position_nav_pct,
            max_daily_drawdown_pct=self.config.risk.max_daily_drawdown_pct,
            max_total_drawdown_pct=self.config.risk.max_total_drawdown_pct,
            max_correlation=self.config.risk.max_correlation,
            order_limit_per_minute=self.config.risk.order_limit_per_minute,
        )
        return RiskManager(limits)

    def _build_order(
        self,
        strategy_id: str,
        symbol: str,
        side: Side,
        quantity: Decimal | None,
        target_quote: Decimal | None,
        price: Decimal,
    ) -> Order:
        qty = quantity if quantity is not None else self._quantity(target_quote or Decimal("0"), price)
        if qty <= 0:
            raise ValueError("Order quantity must be positive.")
        return Order(strategy_id, symbol, side, qty, OrderType.MARKET, price=price)

    def _paper_fill(self, order: Order, snapshot: MarketSnapshot) -> Fill:
        slippage = SlippageModel(self.config.execution.slippage_bps)
        fees = FeeSchedule(self.config.execution.maker_fee_bps, self.config.execution.taker_fee_bps)
        price = slippage.estimate_price(snapshot.last_price, order.side)
        fee = fees.calculate(order.quantity * price, liquidity="taker")
        return Fill(order.order_id, order.symbol, order.side, order.quantity, price, fee, "taker", snapshot.timestamp)

    def _spot_sell_check(self, portfolio: Portfolio, order: Order) -> str:
        if order.side != Side.SELL:
            return ""
        position = portfolio.positions.get(order.symbol)
        held = position.quantity if position is not None else Decimal("0")
        if order.quantity > max(held, Decimal("0")):
            return "spot paper account cannot sell more than current long inventory"
        return ""

    def _filled_payload(self, snapshot: MarketSnapshot, order: Order, fill: Fill, portfolio: Portfolio) -> dict[str, Any]:
        return {
            "status": "filled",
            "symbol": order.symbol,
            "side": order.side.value,
            "quantity": str(order.quantity),
            "price": str(fill.price),
            "fee": str(fill.fee),
            "nav": str(portfolio.nav()),
            "cash": str(portfolio.cash),
            "market_timestamp": snapshot.timestamp.isoformat(),
        }

    def _rejected_payload(
        self,
        snapshot: MarketSnapshot,
        order: Order,
        reason: str,
        portfolio: Portfolio,
    ) -> dict[str, Any]:
        return {
            "status": "rejected",
            "reason": reason,
            "symbol": order.symbol,
            "side": order.side.value,
            "quantity": str(order.quantity),
            "nav": str(portfolio.nav()),
            "market_timestamp": snapshot.timestamp.isoformat(),
        }

    def _portfolio_payload(self, portfolio: Portfolio) -> dict[str, Any]:
        return {
            "cash": str(portfolio.cash),
            "nav": str(portfolio.nav()),
            "quote_currency": portfolio.quote_currency,
            "positions": {
                symbol: {
                    "quantity": str(position.quantity),
                    "avg_entry_price": str(position.avg_entry_price),
                    "mark_price": str(position.mark_price),
                    "market_value": str(position.market_value),
                    "unrealized_pnl": str(position.unrealized_pnl),
                    "realized_pnl": str(position.realized_pnl),
                }
                for symbol, position in sorted(portfolio.positions.items())
            },
        }

    def _failed_preflight(
        self,
        order: Order,
        requested: Decimal,
        reference_price: Decimal,
        errors: list[str],
    ) -> OrderPreflight:
        risk = self._risk_manager().check_order(order, self._load_portfolio())
        return OrderPreflight(
            symbol=order.symbol,
            side=order.side,
            requested_quantity=requested,
            normalized_quantity=order.quantity,
            reference_price=reference_price,
            notional=order.quantity * reference_price,
            risk_approved=risk.approved,
            risk_reason=risk.reason,
            exchange_approved=False,
            exchange_errors=errors,
            min_notional=Decimal("0"),
            quantity_step=Decimal("0"),
            price_tick=Decimal("0"),
        )

    def _quantity(self, target_quote: Decimal, price: Decimal) -> Decimal:
        if price <= 0:
            return Decimal("0")
        return (target_quote / price).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)


def default_state_store(root: Path | None = None) -> PaperStateStore:
    """Build the default paper state store.

    Args:
        root: Optional project root.

    Returns:
        Paper state store.
    """
    base = root or Path.cwd()
    return PaperStateStore(base / "state" / "paper_portfolio.json")
