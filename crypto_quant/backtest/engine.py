"""Event-driven backtest engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, ROUND_DOWN

from crypto_quant.backtest.analytics import PerformanceAnalytics
from crypto_quant.data.base import BaseDataGateway
from crypto_quant.data.models import KlineData
from crypto_quant.data.quality import DataQualityChecker, DataQualityReport
from crypto_quant.enums import Side
from crypto_quant.events import Event, EventEngine, EventType
from crypto_quant.execution.adapters import SimulatedExchangeAdapter
from crypto_quant.execution.models import Fill, Order, OrderType
from crypto_quant.execution.oms import OrderManagementSystem
from crypto_quant.portfolio.portfolio import Portfolio
from crypto_quant.risk.manager import RiskManager
from crypto_quant.strategy.base import BaseStrategy
from crypto_quant.strategy.signals import SignalData


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Backtest result bundle."""

    metrics: dict[str, float]
    monthly_returns: dict[str, float]
    benchmark_return: float
    equity_curve: list[tuple[object, Decimal]]
    orders: list[Order]
    fills: list[Fill]
    quality_reports: list[DataQualityReport]


class BacktestEngine:
    """Deterministic event-driven backtester."""

    def __init__(
        self,
        *,
        data_gateway: BaseDataGateway,
        symbols: list[str],
        interval: str,
        strategies: list[BaseStrategy],
        portfolio: Portfolio,
        risk_manager: RiskManager,
        oms: OrderManagementSystem,
        exchange_adapter: SimulatedExchangeAdapter,
        latency_ms: int = 0,
    ) -> None:
        self.data_gateway = data_gateway
        self.symbols = symbols
        self.interval = interval
        self.strategies = strategies
        self.portfolio = portfolio
        self.risk_manager = risk_manager
        self.oms = oms
        self.exchange_adapter = exchange_adapter
        self.latency_ms = latency_ms
        self.event_engine = oms.event_engine or EventEngine()
        self.analytics = PerformanceAnalytics()
        self.quality_checker = DataQualityChecker(
            stale_after=timedelta(hours=3),
            expected_interval=timedelta(hours=1),
        )
        self._latest_bars: dict[str, KlineData] = {}
        self._closes: list[Decimal] = []
        self._quality_reports: list[DataQualityReport] = []
        self._closed_trade_pnls: list[Decimal] = []
        self._position_realized: dict[str, Decimal] = {}
        self._wire_events()

    async def run(self) -> BacktestResult:
        """Run the full backtest.

        Returns:
            Backtest metrics, fills, orders, and equity curve.
        """
        for strategy in self.strategies:
            strategy.set_event_engine(self.event_engine)
            await strategy.on_init()
        async for bar in self.data_gateway.stream_bars(self.symbols, self.interval):
            await self._process_bar(bar)
        return self._build_result()

    async def _process_bar(self, bar: KlineData) -> None:
        self.exchange_adapter.set_market_bar(bar)
        self._latest_bars[bar.symbol] = bar
        self._closes.append(bar.close)
        self._quality_reports.append(self.quality_checker.validate_bar(bar))
        self.portfolio.mark_to_market(bar.symbol, bar.close, bar.timestamp)
        self.risk_manager.update_equity(self.portfolio.nav(), bar.timestamp)
        await self.event_engine.publish(Event(EventType.BAR, bar))
        await self.event_engine.drain()
        self.portfolio.mark_to_market(bar.symbol, bar.close, bar.timestamp)

    def _wire_events(self) -> None:
        self.event_engine.subscribe(EventType.BAR, self._on_bar)
        self.event_engine.subscribe(EventType.SIGNAL, self._on_signal)
        self.event_engine.subscribe(EventType.FILL, self._on_fill)
        self.event_engine.subscribe(EventType.ORDER, self._on_order)

    async def _on_bar(self, event: Event) -> None:
        bar = event.payload
        if not isinstance(bar, KlineData):
            return
        for strategy in self.strategies:
            await strategy.on_bar(bar)

    async def _on_signal(self, event: Event) -> None:
        signal = event.payload
        if not isinstance(signal, SignalData):
            return
        bar = self._latest_bars[signal.symbol]
        quantity = self._quantity_from_signal(signal, bar)
        if quantity <= 0:
            return
        order = self.oms.create_order(
            strategy_id=signal.strategy_id,
            symbol=signal.symbol,
            side=signal.side,
            quantity=quantity,
            order_type=OrderType.MARKET,
            price=bar.close,
        )
        decision = self.risk_manager.check_order(order, self.portfolio, timestamp=signal.timestamp)
        if not decision.approved:
            return
        self.risk_manager.register_order(order, signal.timestamp)
        await self.oms.submit(order)

    async def _on_fill(self, event: Event) -> None:
        fill = event.payload
        if not isinstance(fill, Fill):
            return
        before = self._position_realized.get(fill.symbol, Decimal("0"))
        self.portfolio.apply_fill(fill)
        position = self.portfolio.positions[fill.symbol]
        after = position.realized_pnl
        if after != before:
            self._closed_trade_pnls.append(after - before)
        self._position_realized[fill.symbol] = after

    async def _on_order(self, event: Event) -> None:
        order = event.payload
        if not isinstance(order, Order):
            return
        for strategy in self.strategies:
            if strategy.strategy_id == order.strategy_id:
                await strategy.on_order(order)

    def _quantity_from_signal(self, signal: SignalData, bar: KlineData) -> Decimal:
        if signal.quantity is not None:
            return signal.quantity
        position = self.portfolio.positions.get(signal.symbol)
        if signal.side == Side.SELL and position is not None and position.quantity > 0:
            return abs(position.quantity)
        if signal.target_notional is None or bar.close <= 0:
            return Decimal("0")
        return (signal.target_notional / bar.close).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)

    def _build_result(self) -> BacktestResult:
        equity_curve = [(snapshot.timestamp, snapshot.nav) for snapshot in self.portfolio.history]
        metrics = self.analytics.summarize(equity_curve, self._closed_trade_pnls)
        monthly = self.analytics.monthly_returns(equity_curve)
        benchmark = self.analytics.benchmark_buy_hold(self._closes)
        return BacktestResult(
            metrics=metrics,
            monthly_returns=monthly,
            benchmark_return=benchmark,
            equity_curve=equity_curve,
            orders=list(self.oms.orders.values()),
            fills=list(self.oms.fills),
            quality_reports=self._quality_reports,
        )

